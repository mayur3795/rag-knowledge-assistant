"""Token-aware text chunking engine with page metadata preservation."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.config import DEFAULT_MAX_CHUNK_CHARS, DEFAULT_MAX_CHUNKS_PER_DOCUMENT, PROJECT_ROOT
from src.exceptions import DocumentProcessingError, ValidationError
from src.models.document import DocumentChunk, ExtractedDocument, ExtractedPage

logger = logging.getLogger(__name__)

DEFAULT_CHUNK_SIZE_TOKENS = 800
DEFAULT_CHUNK_OVERLAP_TOKENS = 120
DEFAULT_TOKENIZER_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_TOKENIZER_CACHE_DIR = str(PROJECT_ROOT / ".cache" / "models")

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_FALLBACK_TOKEN_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)


class ChunkingError(DocumentProcessingError, ValidationError):
    """Raised when chunking configuration or input documents are invalid."""


@dataclass(frozen=True)
class ChunkingConfig:
    """Configuration for token-based document chunking."""

    chunk_size: int = DEFAULT_CHUNK_SIZE_TOKENS
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP_TOKENS
    tokenizer_model: str = DEFAULT_TOKENIZER_MODEL
    cache_dir: str | None = os.getenv("MODEL_CACHE_DIR", "").strip() or DEFAULT_TOKENIZER_CACHE_DIR

    def __post_init__(self) -> None:
        if self.chunk_size <= 0:
            raise ChunkingError("chunk_size must be greater than 0.")
        if self.chunk_overlap < 0:
            raise ChunkingError("chunk_overlap cannot be negative.")
        if self.chunk_overlap >= self.chunk_size:
            raise ChunkingError("chunk_overlap must be smaller than chunk_size.")


@dataclass(frozen=True)
class _Segment:
    """Atomic text unit tied to its originating page number."""

    page_number: int
    text: str
    token_count: int
    separator: str = "\n\n"


@lru_cache(maxsize=4)
def _load_hf_tokenizer(model_name: str, cache_dir: str | None):
    """Lazily load and cache a HuggingFace tokenizer, reusing cached model tokenizer first."""
    from src.services.embedding_service import get_cached_tokenizer

    if cache_dir:
        shared_tok = get_cached_tokenizer(model_name=model_name, cache_dir=Path(cache_dir))
        if shared_tok is not None:
            return shared_tok

    from transformers import AutoTokenizer

    kwargs: dict[str, object] = {}
    if cache_dir:
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        kwargs["cache_dir"] = cache_dir

    try:
        tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True, **kwargs)
    except Exception:  # noqa: BLE001
        tokenizer = AutoTokenizer.from_pretrained(model_name, **kwargs)
    return tokenizer


def fallback_token_count(text: str) -> int:
    """Deterministic subword-like token estimator used when HF tokenizer is unavailable."""
    if not text or not text.strip():
        return 0
    count = 0
    for token in _FALLBACK_TOKEN_RE.findall(text):
        # Long alphanumeric strings (e.g., identifiers/URLs) typically split into ~4-char subwords.
        count += max(1, (len(token) + 3) // 4) if token.isalnum() and len(token) > 6 else 1
    return count


def build_token_counter(
    model_name: str = DEFAULT_TOKENIZER_MODEL,
    cache_dir: str | None = None,
    *,
    allow_fallback: bool = True,
) -> Callable[[str], int]:
    """Build a token-counting callable using the model tokenizer, with optional fallback."""
    try:
        tokenizer = _load_hf_tokenizer(model_name, cache_dir)
    except Exception as exc:  # noqa: BLE001
        if not allow_fallback:
            raise ChunkingError(
                f"Failed to load tokenizer '{model_name}' ({type(exc).__name__})."
            ) from exc
        logger.warning(
            "Model tokenizer unavailable (%s); using deterministic fallback token counter.",
            type(exc).__name__,
        )
        return fallback_token_count

    def _count(text: str) -> int:
        if not text or not text.strip():
            return 0
        # Temporarily suppress HF "Token indices sequence length > max_length" warning without mutating tokenizer.
        tok_logger = logging.getLogger("transformers.tokenization_utils_base")
        prev_level = tok_logger.level
        tok_logger.setLevel(logging.ERROR)
        try:
            return len(tokenizer.encode(text, add_special_tokens=False, truncation=False))
        finally:
            tok_logger.setLevel(prev_level)

    return _count


def _split_oversized_text(
    text: str,
    max_tokens: int,
    count_tokens: Callable[[str], int],
    *,
    separator: str,
) -> list[tuple[str, str]]:
    """Split text exceeding `max_tokens` along sentence, line, or word boundaries."""
    if count_tokens(text) <= max_tokens:
        return [(text, separator)]

    # First try splitting by single newlines, then by sentences.
    parts = [p.strip() for p in text.split("\n") if p.strip()]
    join_sep = "\n"
    if len(parts) <= 1:
        parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(text) if p.strip()]
        join_sep = " "

    # If a single sentence/line still exceeds max_tokens, split on word boundaries.
    if len(parts) <= 1:
        words = text.split()
        if not words:
            return []
        result: list[tuple[str, str]] = []
        current_words: list[str] = []
        for word in words:
            candidate = " ".join([*current_words, word])
            if current_words and count_tokens(candidate) > max_tokens:
                result.append((" ".join(current_words), " "))
                current_words = [word]
            else:
                current_words.append(word)
        if current_words:
            result.append((" ".join(current_words), " "))
        return result

    result = []
    current_parts: list[str] = []
    for part in parts:
        if count_tokens(part) > max_tokens:
            if current_parts:
                result.append((join_sep.join(current_parts), join_sep))
                current_parts = []
            result.extend(
                _split_oversized_text(
                    part,
                    max_tokens,
                    count_tokens,
                    separator=join_sep,
                )
            )
            continue

        candidate = join_sep.join([*current_parts, part])
        if current_parts and count_tokens(candidate) > max_tokens:
            result.append((join_sep.join(current_parts), join_sep))
            current_parts = [part]
        else:
            current_parts.append(part)

    if current_parts:
        result.append((join_sep.join(current_parts), join_sep))

    return result


def _pages_to_segments(
    pages: list[ExtractedPage],
    max_tokens: int,
    count_tokens: Callable[[str], int],
) -> list[_Segment]:
    """Break document pages into ordered atomic segments bounded by `max_tokens`."""
    segments: list[_Segment] = []

    for page in pages:
        paragraphs = [p.strip() for p in page.text.split("\n\n") if p.strip()]
        for paragraph in paragraphs:
            for piece, sep in _split_oversized_text(
                paragraph,
                max_tokens,
                count_tokens,
                separator="\n\n",
            ):
                tok = count_tokens(piece)
                if piece.strip() and tok > 0:
                    segments.append(
                        _Segment(
                            page_number=page.page_number,
                            text=piece,
                            token_count=tok,
                            separator=sep,
                        )
                    )

    return segments


def _join_segments(segments: list[_Segment]) -> str:
    """Join segments cleanly using appropriate paragraph or inline separators."""
    if not segments:
        return ""
    parts = [segments[0].text]
    for prev, curr in zip(segments, segments[1:]):
        sep = "\n\n" if prev.page_number != curr.page_number else curr.separator
        parts.append(sep)
        parts.append(curr.text)
    return "".join(parts).strip()


def _dedupe_page_numbers(segments: list[_Segment]) -> list[int]:
    """Return ordered unique page numbers covered by a list of segments."""
    seen: set[int] = set()
    ordered: list[int] = []
    for seg in segments:
        if seg.page_number not in seen:
            seen.add(seg.page_number)
            ordered.append(seg.page_number)
    return ordered


def chunk_document(
    document: ExtractedDocument,
    config: ChunkingConfig | None = None,
    *,
    token_counter: Callable[[str], int] | None = None,
    max_chunks: int = DEFAULT_MAX_CHUNKS_PER_DOCUMENT,
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> list[DocumentChunk]:
    """Split an ExtractedDocument into overlapping, token-bounded DocumentChunks."""
    if max_chunks <= 0:
        raise ChunkingError("max_chunks must be a positive integer.")
    if max_chunk_chars <= 0:
        raise ChunkingError("max_chunk_chars must be a positive integer.")

    cfg = config or ChunkingConfig()
    count_tokens = token_counter or build_token_counter(
        cfg.tokenizer_model,
        cfg.cache_dir,
    )

    segments = _pages_to_segments(document.pages, cfg.chunk_size, count_tokens)
    if not segments:
        raise ChunkingError("Cannot create chunks: document contains no extractable tokens.")

    chunks: list[DocumentChunk] = []
    start_idx = 0
    prev_end_idx = 0
    n_segments = len(segments)

    while start_idx < n_segments:
        window: list[_Segment] = []
        window_token_sum = 0
        window_char_len = 0
        end_idx = start_idx

        while end_idx < n_segments:
            next_seg = segments[end_idx]
            sep_len = 2 if window else 0
            next_char_len = window_char_len + sep_len + len(next_seg.text)
            if window and next_char_len > max_chunk_chars:
                break

            candidate_segments = [*window, next_seg]
            est_tokens = window_token_sum + next_seg.token_count
            # Avoid O(K^2) re-tokenizations while clearly under the chunk budget,
            # verifying exact joined token counts whenever approaching `chunk_size`.
            if window and est_tokens + len(window) > int(cfg.chunk_size * 0.9):
                candidate_tokens = count_tokens(_join_segments(candidate_segments))
                if candidate_tokens > cfg.chunk_size:
                    break
            window = candidate_segments
            window_token_sum = est_tokens
            window_char_len = next_char_len
            end_idx += 1

        # Guarantee forward progress and avoid emitting trailing duplicate overlap-only chunks.
        if end_idx <= prev_end_idx and end_idx < n_segments:
            window = segments[prev_end_idx : prev_end_idx + 1]
            end_idx = prev_end_idx + 1
        elif end_idx <= prev_end_idx and end_idx == n_segments:
            break

        chunk_text = _join_segments(window)
        if len(chunk_text) > max_chunk_chars:
            raise ChunkingError(
                f"Generated chunk ({len(chunk_text)} chars) exceeds maximum allowed chunk length "
                f"of {max_chunk_chars} characters."
            )
        if chunk_text:
            if len(chunks) >= max_chunks:
                raise ChunkingError(
                    f"Document produces more than the maximum allowed {max_chunks} chunks."
                )
            page_numbers = _dedupe_page_numbers(window)
            chunks.append(
                DocumentChunk(
                    chunk_index=len(chunks),
                    content=chunk_text,
                    page_number=page_numbers[0] if page_numbers else None,
                    metadata={
                        "page_numbers": page_numbers,
                        "start_page": page_numbers[0] if page_numbers else None,
                        "end_page": page_numbers[-1] if page_numbers else None,
                        "spans_multiple_pages": len(page_numbers) > 1,
                        "token_count": count_tokens(chunk_text),
                        "char_count": len(chunk_text),
                    },
                )
            )

        prev_end_idx = end_idx
        if end_idx >= n_segments:
            break

        if cfg.chunk_overlap == 0:
            start_idx = end_idx
            continue

        # Walk backwards from end_idx to preserve up to `chunk_overlap` tokens.
        overlap_tokens = 0
        overlap_start = end_idx
        while overlap_start > start_idx + 1:
            candidate_idx = overlap_start - 1
            seg_tokens = segments[candidate_idx].token_count
            if overlap_tokens + seg_tokens > cfg.chunk_overlap:
                break
            overlap_tokens += seg_tokens
            overlap_start = candidate_idx

        start_idx = overlap_start if overlap_start < end_idx else end_idx

    return chunks
