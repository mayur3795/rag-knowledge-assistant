"""Authenticated user-scoped semantic search and retrieval service."""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from src.exceptions import generate_correlation_id
from src.models.auth import AuthSession
from src.observability import METRICS
from src.models.retrieval import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    MAX_TOP_K,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalValidationError,
    RetrievedChunk,
    validate_query_text,
    validate_similarity_threshold,
    validate_top_k,
)
from src.repositories.retrieval_repository import RetrievalRepository
from src.services.auth_service import AuthService
from src.services.embedding_service import EmbeddingService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetrievalConfig:
    """Configurable defaults for Top-K and similarity threshold filtering."""

    default_top_k: int = DEFAULT_TOP_K
    max_top_k: int = MAX_TOP_K
    default_similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD

    def __post_init__(self) -> None:
        if isinstance(self.max_top_k, bool) or not isinstance(self.max_top_k, int) or self.max_top_k < 1:
            raise RetrievalValidationError("max_top_k must be a positive integer.")
        validate_top_k(self.default_top_k, max_top_k=self.max_top_k)
        validate_similarity_threshold(self.default_similarity_threshold)

    @classmethod
    def from_env(cls) -> RetrievalConfig:
        """Load retrieval defaults from environment variables with safe fallbacks."""
        raw_k = os.getenv("RETRIEVAL_TOP_K", "").strip()
        raw_thresh = os.getenv("RETRIEVAL_SIMILARITY_THRESHOLD", "").strip()

        top_k = DEFAULT_TOP_K
        if raw_k:
            try:
                top_k = int(raw_k)
            except ValueError as exc:
                raise RetrievalValidationError(
                    "Invalid RETRIEVAL_TOP_K environment variable: must be an integer."
                ) from exc

        threshold = DEFAULT_SIMILARITY_THRESHOLD
        if raw_thresh:
            try:
                threshold = float(raw_thresh)
            except ValueError as exc:
                raise RetrievalValidationError(
                    "Invalid RETRIEVAL_SIMILARITY_THRESHOLD environment variable: must be a float."
                ) from exc

        return cls(
            default_top_k=top_k,
            default_similarity_threshold=threshold,
        )


class RetrievalService:
    """Coordinates auth checks, query embedding, and user-scoped pgvector search."""

    def __init__(
        self,
        *,
        embedding_service: EmbeddingService | None = None,
        repository: RetrievalRepository | None = None,
        auth_service: AuthService | None = None,
        auth_validator: Callable[[AuthSession | None], AuthSession] | None = None,
        config: RetrievalConfig | None = None,
        graph_retrieval_service: object | None = None,
    ) -> None:
        self.config = config or RetrievalConfig.from_env()
        self.embedding_service = embedding_service or EmbeddingService()
        self.repository = repository or RetrievalRepository(
            expected_dimension=self.embedding_service.expected_dimension,
            max_top_k=self.config.max_top_k,
        )
        self._auth_service = auth_service
        self._auth_validator = auth_validator
        self._graph_retrieval_service = graph_retrieval_service

    def _validate_session(
        self,
        auth_session: AuthSession | None,
        *,
        verify_remote: bool = True,
    ) -> AuthSession:
        if self._auth_validator is not None:
            return self._auth_validator(auth_session)
        if self._auth_service is None:
            self._auth_service = AuthService()
        return self._auth_service.validate_session(auth_session, verify_remote=verify_remote)

    def _run_vector_search(
        self,
        valid_session: AuthSession,
        cleaned_query: str,
        *,
        top_k: int,
        similarity_threshold: float,
        document_id: str | None,
    ) -> list[RetrievedChunk]:
        query_embedding = self.embedding_service.embed_query(cleaned_query)
        if len(query_embedding) != self.embedding_service.expected_dimension:
            raise RetrievalValidationError(
                f"Query embedding dimension mismatch: expected "
                f"{self.embedding_service.expected_dimension}, got {len(query_embedding)}."
            )

        raw_chunks = self.repository.search_similar_chunks(
            valid_session,
            query_embedding,
            top_k=top_k,
            similarity_threshold=similarity_threshold,
            document_id=document_id,
        )

        # Deduplicate both by (document_id, chunk_index) and by content fingerprint
        # so re-uploaded identical documents never produce duplicate [S1]/[S2] citations.
        import hashlib

        filtered: list[RetrievedChunk] = []
        seen_keys: set[tuple[str, int]] = set()
        seen_content_keys: set[tuple[str, int, str]] = set()
        for chunk in sorted(raw_chunks, key=lambda item: item.similarity, reverse=True):
            key = (chunk.document_id, chunk.chunk_index)
            norm_text = " ".join(chunk.content.split()).lower()
            content_hash = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()[:16]
            content_key = (chunk.file_name.strip().lower(), chunk.chunk_index, content_hash)
            if (
                key in seen_keys
                or content_key in seen_content_keys
                or chunk.similarity < similarity_threshold
            ):
                continue
            seen_keys.add(key)
            seen_content_keys.add(content_key)
            filtered.append(chunk)

        return filtered[:top_k]

    @staticmethod
    def _graph_evidence_to_chunk(
        ev: object,
        pg_row: dict[str, object] | None,
    ) -> RetrievedChunk | None:
        if pg_row is None:
            return None
        content = str(pg_row.get("content") or "").strip()
        if not content:
            return None
        meta = dict(pg_row.get("metadata") or {}) if isinstance(pg_row.get("metadata"), dict) else {}
        page_num = pg_row.get("page_number")
        if page_num is None:
            page_num = getattr(ev, "page_number", None)
        raw_pages = meta.get("page_numbers")
        page_numbers = (
            [int(p) for p in raw_pages if isinstance(p, int)]
            if isinstance(raw_pages, list)
            else ([int(page_num)] if isinstance(page_num, int) else [])
        )
        rel_path = getattr(ev, "relationship_path", "") or ""
        if rel_path:
            meta["graph_path"] = rel_path
        ent_names = list(getattr(ev, "entity_names", []) or [])
        if ent_names:
            meta["graph_entities"] = ent_names
        claim_text = getattr(ev, "claim_text", None)
        if claim_text:
            meta["graph_claim"] = str(claim_text)
        return RetrievedChunk(
            document_id=str(getattr(ev, "document_id")),
            file_name=str(getattr(ev, "file_name")),
            chunk_index=int(getattr(ev, "chunk_index")),
            content=content,
            page_number=int(page_num) if isinstance(page_num, int) else None,
            page_numbers=page_numbers,
            similarity=round(float(getattr(ev, "score", 0.6)), 4),
            metadata=meta,
        )

    def retrieve(
        self,
        query: str,
        *,
        auth_session: AuthSession | None = None,
        top_k: int | None = None,
        similarity_threshold: float | None = None,
        document_id: str | None = None,
        verify_remote: bool = True,
        retrieval_mode: str = "vector",
    ) -> RetrievalResponse:
        """Search indexed chunks using 'vector', 'graph', or 'hybrid' retrieval.

        Set `verify_remote=False` only when the caller already validated the session
        within its TTL; PostgreSQL RLS and `current_user_is_active()` are still enforced
        on every `match_document_chunks` RPC call and every graph ownership re-validation.
        """
        started = time.perf_counter()
        cid = generate_correlation_id()

        valid_session = self._validate_session(auth_session, verify_remote=verify_remote)
        cleaned_query = validate_query_text(query)
        resolved_k = validate_top_k(
            self.config.default_top_k if top_k is None else top_k,
            max_top_k=self.config.max_top_k,
        )
        resolved_threshold = validate_similarity_threshold(
            self.config.default_similarity_threshold
            if similarity_threshold is None
            else similarity_threshold
        )

        normalized_mode = (retrieval_mode or "vector").strip().lower()
        if normalized_mode not in {"vector", "graph", "hybrid"}:
            raise RetrievalValidationError(
                f"Unsupported retrieval_mode: {retrieval_mode!r}. Use 'vector', 'graph', or 'hybrid'."
            )

        cleaned_doc_id: str | None = None
        if document_id is not None:
            if not isinstance(document_id, str) or not document_id.strip():
                raise RetrievalValidationError("document_id must be a non-empty UUID string.")
            try:
                cleaned_doc_id = str(uuid.UUID(document_id.strip()))
            except ValueError as exc:
                raise RetrievalValidationError("document_id must be a valid UUID string.") from exc

        vector_chunks: list[RetrievedChunk] = []
        graph_chunks: list[RetrievedChunk] = []
        graph_evidence_dicts: list[dict[str, object]] = []
        graph_entities: list[str] = []
        graph_paths: list[str] = []
        fallback_used = False
        effective_mode = normalized_mode

        if normalized_mode in {"vector", "hybrid"}:
            vector_chunks = self._run_vector_search(
                valid_session,
                cleaned_query,
                top_k=resolved_k,
                similarity_threshold=resolved_threshold,
                document_id=cleaned_doc_id,
            )

        if normalized_mode in {"graph", "hybrid"}:
            if self._graph_retrieval_service is None:
                fallback_used = True
                effective_mode = "vector"
                if normalized_mode == "graph":
                    vector_chunks = self._run_vector_search(
                        valid_session,
                        cleaned_query,
                        top_k=resolved_k,
                        similarity_threshold=resolved_threshold,
                        document_id=cleaned_doc_id,
                    )
            else:
                try:
                    ev_list, pg_map = self._graph_retrieval_service.retrieve_evidence(  # type: ignore[attr-defined]
                        cleaned_query,
                        auth_session=valid_session,
                        top_k=resolved_k,
                        document_id=cleaned_doc_id,
                    )
                    seen_entities: set[str] = set()
                    seen_paths: set[str] = set()
                    for ev in ev_list:
                        chunk_obj = self._graph_evidence_to_chunk(ev, pg_map.get(ev.chunk_id))
                        if chunk_obj is not None:
                            graph_chunks.append(chunk_obj)
                        graph_evidence_dicts.append(
                            {
                                "document_id": ev.document_id,
                                "file_name": ev.file_name,
                                "chunk_id": ev.chunk_id,
                                "chunk_index": ev.chunk_index,
                                "page_number": ev.page_number,
                                "source_reference": ev.source_reference,
                                "entity_names": list(ev.entity_names),
                                "relationship_path": ev.relationship_path,
                                "relationship_type": ev.relationship_type,
                                "hop_count": ev.hop_count,
                                "confidence": ev.confidence,
                                "claim_text": ev.claim_text,
                                "score": ev.score,
                            }
                        )
                        for ent in ev.entity_names:
                            if ent and ent not in seen_entities:
                                seen_entities.add(ent)
                                graph_entities.append(ent)
                        if ev.relationship_path and ev.relationship_path not in seen_paths:
                            seen_paths.add(ev.relationship_path)
                            graph_paths.append(ev.relationship_path)
                except Exception as exc:  # noqa: BLE001
                    fallback_used = True
                    effective_mode = "vector"
                    logger.warning(
                        "Graph retrieval unavailable [cid=%s user_id=%s type=%s]; falling back to Vector RAG.",
                        cid,
                        valid_session.user_id,
                        type(exc).__name__,
                    )
                    if not vector_chunks:
                        vector_chunks = self._run_vector_search(
                            valid_session,
                            cleaned_query,
                            top_k=resolved_k,
                            similarity_threshold=resolved_threshold,
                            document_id=cleaned_doc_id,
                        )

        # Fuse vector + graph evidence with deduplication and dual-evidence boost.
        if effective_mode == "vector":
            final_results = vector_chunks[:resolved_k]
        elif effective_mode == "graph":
            final_results = sorted(graph_chunks, key=lambda item: item.similarity, reverse=True)[:resolved_k]
        else:
            fused: dict[tuple[str, int], RetrievedChunk] = {}
            for vc in vector_chunks:
                fused[(vc.document_id, vc.chunk_index)] = vc
            for gc in graph_chunks:
                key = (gc.document_id, gc.chunk_index)
                existing = fused.get(key)
                if existing is None:
                    fused[key] = gc
                else:
                    merged_meta = dict(existing.metadata)
                    for meta_key in ("graph_path", "graph_entities", "graph_claim"):
                        if meta_key in gc.metadata:
                            merged_meta[meta_key] = gc.metadata[meta_key]
                    boosted_score = round(min(1.0, max(existing.similarity, gc.similarity) + 0.08), 4)
                    fused[key] = RetrievedChunk(
                        document_id=existing.document_id,
                        file_name=existing.file_name,
                        chunk_index=existing.chunk_index,
                        content=existing.content,
                        page_number=existing.page_number,
                        page_numbers=list(existing.page_numbers),
                        similarity=boosted_score,
                        metadata=merged_meta,
                    )
            final_results = sorted(fused.values(), key=lambda item: item.similarity, reverse=True)[:resolved_k]

        elapsed = round(time.perf_counter() - started, 3)
        METRICS.increment("retrievals_total")
        METRICS.record_timing("retrieval", elapsed * 1000.0)
        logger.info(
            "Retrieval completed [cid=%s op=retrieve mode=%s fallback=%s user_id=%s results=%d "
            "graph_entities=%d top_k=%d threshold=%.2f duration_ms=%.1f].",
            cid,
            effective_mode,
            fallback_used,
            valid_session.user_id,
            len(final_results),
            len(graph_entities),
            resolved_k,
            resolved_threshold,
            elapsed * 1000.0,
        )

        return RetrievalResponse(
            query=cleaned_query,
            results=final_results,
            top_k=resolved_k,
            similarity_threshold=resolved_threshold,
            duration_seconds=elapsed,
            retrieval_mode=effective_mode,
            graph_evidence=graph_evidence_dicts,
            graph_entities=graph_entities,
            graph_paths=graph_paths,
            fallback_used=fallback_used,
        )

    def retrieve_from_request(
        self,
        request: RetrievalRequest,
        *,
        auth_session: AuthSession | None = None,
        verify_remote: bool = True,
    ) -> RetrievalResponse:
        """Execute semantic search from a validated `RetrievalRequest` object."""
        return self.retrieve(
            request.query,
            auth_session=auth_session,
            top_k=request.top_k,
            similarity_threshold=request.similarity_threshold,
            document_id=request.document_id,
            verify_remote=verify_remote,
        )
