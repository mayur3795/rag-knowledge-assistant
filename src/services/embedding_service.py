"""Local CPU embedding generation service using sentence-transformers."""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from src.config import PROJECT_ROOT
from src.exceptions import EmbeddingBaseError

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EXPECTED_EMBEDDING_DIMENSION = 384
DEFAULT_MODEL_CACHE_DIR = PROJECT_ROOT / ".cache" / "models"


class EmbeddingError(EmbeddingBaseError, RuntimeError):
    """Base error for embedding model loading and vector generation."""


class EmbeddingModelLoadError(EmbeddingError):
    """Raised when the local embedding model fails to load."""


class EmptyEmbeddingInputError(EmbeddingError):
    """Raised when empty text or an empty batch is provided for embedding."""


class InvalidEmbeddingError(EmbeddingError):
    """Raised when generated embeddings fail dimension or numeric validity checks."""


@dataclass(frozen=True)
class EmbeddingConfig:
    """Configuration for local embedding generation."""

    model_name: str = DEFAULT_EMBEDDING_MODEL
    expected_dimension: int = EXPECTED_EMBEDDING_DIMENSION
    cache_dir: Path = DEFAULT_MODEL_CACHE_DIR
    device: str = "cpu"
    batch_size: int = 32
    normalize_embeddings: bool = True

    @classmethod
    def from_env(cls) -> EmbeddingConfig:
        """Build EmbeddingConfig from environment variables with safe defaults."""
        model_name = os.getenv("EMBEDDING_MODEL_NAME", DEFAULT_EMBEDDING_MODEL).strip()
        cache_raw = os.getenv("MODEL_CACHE_DIR", "").strip()
        cache_dir = Path(cache_raw) if cache_raw else DEFAULT_MODEL_CACHE_DIR
        return cls(
            model_name=model_name or DEFAULT_EMBEDDING_MODEL,
            cache_dir=cache_dir,
        )


# Module-level cache keyed by (model_name, cache_dir, device) to prevent duplicate loads.
_MODEL_CACHE: dict[tuple[str, str, str], Any] = {}


def _default_model_loader(model_name: str, cache_dir: Path, device: str) -> Any:
    """Load SentenceTransformer for local CPU inference, preferring offline cache first."""
    from sentence_transformers import SentenceTransformer

    cache_dir.mkdir(parents=True, exist_ok=True)
    try:
        return SentenceTransformer(
            model_name,
            device=device,
            cache_folder=str(cache_dir),
            local_files_only=True,
        )
    except Exception:  # noqa: BLE001
        return SentenceTransformer(
            model_name,
            device=device,
            cache_folder=str(cache_dir),
        )


def get_cached_tokenizer(
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    cache_dir: Path = DEFAULT_MODEL_CACHE_DIR,
    device: str = "cpu",
) -> Any | None:
    """Return the tokenizer from an already-cached SentenceTransformer if present."""
    cache_key = (model_name, str(cache_dir.resolve()), device)
    model = _MODEL_CACHE.get(cache_key)
    return getattr(model, "tokenizer", None) if model is not None else None


class EmbeddingService:
    """Lazily loads and caches `all-MiniLM-L6-v2` for 384-d cosine embeddings."""

    def __init__(
        self,
        config: EmbeddingConfig | None = None,
        *,
        model_loader: Callable[[str, Path, str], Any] | None = None,
    ) -> None:
        self.config = config or EmbeddingConfig.from_env()
        self._model_loader = model_loader or _default_model_loader
        self._model: Any | None = None

    @property
    def expected_dimension(self) -> int:
        """Return the expected embedding vector dimension (384)."""
        return self.config.expected_dimension

    def _get_model(self) -> Any:
        """Lazily load and cache the SentenceTransformer model."""
        if self._model is not None:
            return self._model

        cache_key = (
            self.config.model_name,
            str(self.config.cache_dir.resolve()),
            self.config.device,
        )

        # Only share the module-level cache when using the default production loader.
        if self._model_loader is _default_model_loader and cache_key in _MODEL_CACHE:
            self._model = _MODEL_CACHE[cache_key]
            return self._model

        try:
            model = self._model_loader(
                self.config.model_name,
                self.config.cache_dir,
                self.config.device,
            )
            if hasattr(model, "get_embedding_dimension"):
                model_dim = model.get_embedding_dimension()
            else:
                model_dim = model.get_sentence_embedding_dimension()
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingModelLoadError(
                f"Failed to load embedding model '{self.config.model_name}' ({type(exc).__name__})."
            ) from exc

        if model_dim != self.config.expected_dimension:
            raise InvalidEmbeddingError(
                f"Embedding model dimension mismatch: expected {self.config.expected_dimension}, "
                f"got {model_dim}."
            )

        self._model = model
        if self._model_loader is _default_model_loader:
            _MODEL_CACHE[cache_key] = model

        logger.info(
            "Loaded local embedding model '%s' on device '%s' (dim=%d).",
            self.config.model_name,
            self.config.device,
            model_dim,
        )
        return model

    def validate_embeddings(self, vectors: Sequence[Sequence[float]] | Any) -> list[list[float]]:
        """Validate dimensions and finite numeric values for a batch of vectors."""
        if vectors is None or len(vectors) == 0:
            raise InvalidEmbeddingError("No embedding vectors were produced.")

        expected_dim = self.config.expected_dimension
        if isinstance(vectors, np.ndarray) and np.issubdtype(vectors.dtype, np.number):
            if vectors.ndim != 2 or vectors.shape[1] != expected_dim:
                actual_dim = vectors.shape[1] if vectors.ndim >= 2 else len(vectors)
                raise InvalidEmbeddingError(
                    f"Vector batch has invalid dimension {actual_dim}; expected {expected_dim}."
                )
            if not bool(np.isfinite(vectors).all()):
                raise InvalidEmbeddingError("Embedding batch contains non-finite numeric values.")
            return vectors.tolist()

        validated: list[list[float]] = []

        for idx, vec in enumerate(vectors):
            raw_list = vec.tolist() if hasattr(vec, "tolist") else list(vec)
            if len(raw_list) != expected_dim:
                raise InvalidEmbeddingError(
                    f"Vector at index {idx} has invalid dimension {len(raw_list)}; "
                    f"expected {expected_dim}."
                )

            float_vec: list[float] = []
            for val in raw_list:
                num = float(val)
                if not math.isfinite(num):
                    raise InvalidEmbeddingError(
                        f"Vector at index {idx} contains non-finite numeric values."
                    )
                float_vec.append(num)
            validated.append(float_vec)

        return validated

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate normalized 384-dimensional embeddings for a batch of texts."""
        if not texts:
            raise EmptyEmbeddingInputError("Cannot generate embeddings for an empty text list.")

        cleaned_inputs: list[str] = []
        for idx, item in enumerate(texts):
            if not isinstance(item, str) or not item.strip():
                raise EmptyEmbeddingInputError(
                    f"Cannot generate embedding for empty text at index {idx}."
                )
            cleaned_inputs.append(item)

        model = self._get_model()

        try:
            raw_embeddings = model.encode(
                cleaned_inputs,
                batch_size=self.config.batch_size,
                normalize_embeddings=self.config.normalize_embeddings,
                show_progress_bar=False,
            )
        except EmbeddingError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingError(
                f"Embedding generation failed ({type(exc).__name__})."
            ) from exc

        vectors = self.validate_embeddings(raw_embeddings)
        if len(vectors) != len(cleaned_inputs):
            raise InvalidEmbeddingError(
                f"Embedding count mismatch: expected {len(cleaned_inputs)}, got {len(vectors)}."
            )
        return vectors

    def embed_query(self, query: str) -> list[float]:
        """Generate a normalized 384-dimensional embedding for a single user question."""
        if not isinstance(query, str) or not query.strip():
            raise EmptyEmbeddingInputError("Cannot generate embedding for an empty query.")
        return self.embed_texts([query.strip()])[0]
