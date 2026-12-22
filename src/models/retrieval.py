"""Typed data models and validation constants for semantic retrieval."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from src.exceptions import RetrievalError, ValidationError

DEFAULT_TOP_K = 3
MAX_TOP_K = 10
DEFAULT_SIMILARITY_THRESHOLD = 0.35


class RetrievalValidationError(RetrievalError, ValidationError):
    """Raised when retrieval request parameters are invalid."""


def validate_query_text(query: str) -> str:
    """Validate and normalize a user search question."""
    if not isinstance(query, str) or not query.strip():
        raise RetrievalValidationError("Query must be a non-empty text string.")
    return query.strip()


def validate_top_k(top_k: int, *, max_top_k: int = MAX_TOP_K) -> int:
    """Validate Top-K is a positive integer within the configured maximum."""
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise RetrievalValidationError("top_k must be an integer.")
    if top_k < 1 or top_k > max_top_k:
        raise RetrievalValidationError(
            f"top_k must be between 1 and {max_top_k} (got {top_k})."
        )
    return top_k


def validate_similarity_threshold(threshold: float) -> float:
    """Validate similarity threshold is a finite float in [0.0, 1.0]."""
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise RetrievalValidationError("similarity_threshold must be a number.")
    value = float(threshold)
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise RetrievalValidationError(
            f"similarity_threshold must be a finite number between 0.0 and 1.0 (got {threshold})."
        )
    return value


@dataclass(frozen=True)
class RetrievalRequest:
    """Validated request parameters for semantic chunk retrieval."""

    query: str
    top_k: int = DEFAULT_TOP_K
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD
    document_id: str | None = None

    def __post_init__(self) -> None:
        cleaned_query = validate_query_text(self.query)
        object.__setattr__(self, "query", cleaned_query)
        object.__setattr__(self, "top_k", validate_top_k(self.top_k))
        object.__setattr__(
            self,
            "similarity_threshold",
            validate_similarity_threshold(self.similarity_threshold),
        )
        if self.document_id is not None:
            if not isinstance(self.document_id, str) or not self.document_id.strip():
                raise RetrievalValidationError("document_id must be a non-empty UUID string.")
            object.__setattr__(self, "document_id", self.document_id.strip())


@dataclass(frozen=True)
class RetrievedChunk:
    """A retrieved document chunk enriched with source citation metadata."""

    document_id: str
    file_name: str
    chunk_index: int
    content: str
    page_number: int | None
    page_numbers: list[int]
    similarity: float
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize retrieved chunk into a dictionary suitable for LLM context or JSON."""
        return {
            "document_id": self.document_id,
            "file_name": self.file_name,
            "chunk_index": self.chunk_index,
            "content": self.content,
            "page_number": self.page_number,
            "page_numbers": list(self.page_numbers),
            "similarity": self.similarity,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class RetrievalResponse:
    """Structured response returned by the semantic retrieval engine."""

    query: str
    results: list[RetrievedChunk]
    top_k: int
    similarity_threshold: float
    duration_seconds: float = 0.0
    retrieval_mode: str = "vector"
    graph_evidence: list[dict[str, Any]] = field(default_factory=list)
    graph_entities: list[str] = field(default_factory=list)
    graph_paths: list[str] = field(default_factory=list)
    fallback_used: bool = False

    @property
    def total_results(self) -> int:
        """Return the number of chunks meeting the threshold."""
        return len(self.results)

    @property
    def has_results(self) -> bool:
        """Return True when at least one relevant chunk was retrieved."""
        return len(self.results) > 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full retrieval response into a plain dictionary."""
        return {
            "query": self.query,
            "results": [item.to_dict() for item in self.results],
            "total_results": self.total_results,
            "has_results": self.has_results,
            "top_k": self.top_k,
            "similarity_threshold": self.similarity_threshold,
            "duration_seconds": self.duration_seconds,
            "retrieval_mode": self.retrieval_mode,
            "graph_entities": list(self.graph_entities),
            "graph_paths": list(self.graph_paths),
            "fallback_used": self.fallback_used,
        }


RetrievalResult = RetrievalResponse
