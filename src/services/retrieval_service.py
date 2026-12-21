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
    ) -> None:
        self.config = config or RetrievalConfig.from_env()
        self.embedding_service = embedding_service or EmbeddingService()
        self.repository = repository or RetrievalRepository(
            expected_dimension=self.embedding_service.expected_dimension,
            max_top_k=self.config.max_top_k,
        )
        self._auth_service = auth_service
        self._auth_validator = auth_validator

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

    def retrieve(
        self,
        query: str,
        *,
        auth_session: AuthSession | None = None,
        top_k: int | None = None,
        similarity_threshold: float | None = None,
        document_id: str | None = None,
        verify_remote: bool = True,
    ) -> RetrievalResponse:
        """Search indexed chunks semantically for an authenticated user.

        Set `verify_remote=False` only when the caller already validated the session
        within its TTL; PostgreSQL RLS and `current_user_is_active()` are still enforced
        on every `match_document_chunks` RPC call.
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

        cleaned_doc_id: str | None = None
        if document_id is not None:
            if not isinstance(document_id, str) or not document_id.strip():
                raise RetrievalValidationError("document_id must be a non-empty UUID string.")
            try:
                cleaned_doc_id = str(uuid.UUID(document_id.strip()))
            except ValueError as exc:
                raise RetrievalValidationError("document_id must be a valid UUID string.") from exc

        query_embedding = self.embedding_service.embed_query(cleaned_query)
        if len(query_embedding) != self.embedding_service.expected_dimension:
            raise RetrievalValidationError(
                f"Query embedding dimension mismatch: expected "
                f"{self.embedding_service.expected_dimension}, got {len(query_embedding)}."
            )

        raw_chunks = self.repository.search_similar_chunks(
            valid_session,
            query_embedding,
            top_k=resolved_k,
            similarity_threshold=resolved_threshold,
            document_id=cleaned_doc_id,
        )

        filtered: list[RetrievedChunk] = []
        seen_keys: set[tuple[str, int]] = set()
        for chunk in raw_chunks:
            key = (chunk.document_id, chunk.chunk_index)
            if key in seen_keys or chunk.similarity < resolved_threshold:
                continue
            seen_keys.add(key)
            filtered.append(chunk)

        filtered.sort(key=lambda item: item.similarity, reverse=True)
        final_results = filtered[:resolved_k]

        elapsed = round(time.perf_counter() - started, 3)
        METRICS.increment("retrievals_total")
        METRICS.record_timing("retrieval", elapsed * 1000.0)
        logger.info(
            "Retrieval completed [cid=%s op=retrieve user_id=%s results=%d top_k=%d threshold=%.2f duration_ms=%.1f].",
            cid,
            valid_session.user_id,
            len(final_results),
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
