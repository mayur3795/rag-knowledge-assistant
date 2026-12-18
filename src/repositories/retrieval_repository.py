"""Authenticated user-scoped Supabase pgvector similarity search repository."""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from typing import Any

from src.exceptions import DatabaseError, RetrievalError, generate_correlation_id
from src.models.auth import AuthSession
from src.models.retrieval import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    MAX_TOP_K,
    RetrievalValidationError,
    RetrievedChunk,
    validate_similarity_threshold,
    validate_top_k,
)
from src.repositories.supabase_rest import SupabaseRestClient
from src.services.auth_service import (
    AccountDisabledError,
    AuthenticationError,
    AuthorizationError,
)


class RetrievalPersistenceError(RetrievalError, DatabaseError):
    """Raised when semantic similarity search against Supabase fails."""


def _normalize_cosine_similarity(cosine_distance: float) -> float:
    """Convert pgvector cosine distance (<=>) into a [0.0, 1.0] similarity score."""
    raw_similarity = 1.0 - float(cosine_distance)
    return round(max(0.0, min(1.0, raw_similarity)), 6)


def _extract_page_numbers(
    page_number: int | None,
    metadata: dict[str, Any] | None,
) -> list[int]:
    """Preserve page numbers from metadata or page_number without inventing values."""
    if isinstance(metadata, dict):
        raw_pages = metadata.get("page_numbers")
        if isinstance(raw_pages, list):
            parsed = [
                int(p)
                for p in raw_pages
                if isinstance(p, int) and not isinstance(p, bool) and p > 0
            ]
            if parsed:
                return parsed
    if page_number is not None and page_number > 0:
        return [page_number]
    return []


def _require_valid_session(auth_session: AuthSession | None) -> AuthSession:
    if auth_session is None or not isinstance(auth_session, AuthSession):
        raise AuthenticationError("Authentication required. Please sign in.")
    if not auth_session.access_token or not auth_session.access_token.strip():
        raise AuthenticationError("Authentication required: missing access token.")
    if auth_session.profile is not None and not auth_session.profile.is_active:
        raise AccountDisabledError("Disabled user accounts cannot perform document retrieval.")
    return auth_session


class RetrievalRepository:
    """User-scoped repository executing `match_document_chunks` RPC under the user's JWT."""

    def __init__(
        self,
        rest_client: SupabaseRestClient | None = None,
        *,
        expected_dimension: int = 384,
        max_top_k: int = MAX_TOP_K,
    ) -> None:
        self._rest = rest_client or SupabaseRestClient()
        self._expected_dimension = expected_dimension
        self._max_top_k = max_top_k

    def _validate_query_embedding(self, query_embedding: Sequence[float]) -> list[float]:
        if not isinstance(query_embedding, Sequence) or isinstance(query_embedding, (str, bytes)):
            raise RetrievalValidationError("query_embedding must be a numeric sequence.")
        if len(query_embedding) != self._expected_dimension:
            raise RetrievalValidationError(
                f"Invalid query embedding dimension: expected {self._expected_dimension}, "
                f"got {len(query_embedding)}."
            )
        cleaned: list[float] = []
        for idx, val in enumerate(query_embedding):
            num = float(val)
            if not math.isfinite(num):
                raise RetrievalValidationError(
                    f"Query embedding contains non-finite value at index {idx}."
                )
            cleaned.append(num)
        return cleaned

    def search_similar_chunks(
        self,
        auth_session: AuthSession | None,
        query_embedding: Sequence[float],
        *,
        top_k: int = DEFAULT_TOP_K,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
        document_id: str | None = None,
    ) -> list[RetrievedChunk]:
        """Retrieve Top-K chunks owned by the authenticated user meeting similarity threshold."""
        session = _require_valid_session(auth_session)
        validated_vector = self._validate_query_embedding(query_embedding)
        validated_k = validate_top_k(top_k, max_top_k=self._max_top_k)
        validated_threshold = validate_similarity_threshold(similarity_threshold)

        clean_doc_id: str | None = None
        if document_id is not None:
            if not isinstance(document_id, str) or not document_id.strip():
                raise RetrievalValidationError("document_id must be a valid UUID string.")
            try:
                clean_doc_id = str(uuid.UUID(document_id.strip()))
            except ValueError as exc:
                raise RetrievalValidationError("document_id must be a valid UUID string.") from exc

        vector_literal = "[" + ",".join(repr(val) for val in validated_vector) + "]"

        try:
            rows = self._rest.rpc(
                session.access_token,
                "match_document_chunks",
                {
                    "query_embedding": vector_literal,
                    "match_count": validated_k,
                    "similarity_threshold": validated_threshold,
                    "filter_document_id": clean_doc_id,
                },
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise RetrievalPersistenceError(
                f"Semantic search query failed ({type(exc).__name__}).",
                operation="match_document_chunks",
                correlation_id=cid,
            ) from exc

        if not isinstance(rows, list):
            return []

        results: list[RetrievedChunk] = []
        seen_keys: set[tuple[str, int]] = set()

        for row in rows:
            doc_id = str(row["document_id"])
            chunk_index = int(row["chunk_index"])
            dedupe_key = (doc_id, chunk_index)
            if dedupe_key in seen_keys:
                continue

            similarity = _normalize_cosine_similarity(float(row["cosine_distance"]))
            if similarity < validated_threshold:
                continue

            seen_keys.add(dedupe_key)
            raw_meta = row.get("metadata")
            metadata = dict(raw_meta) if isinstance(raw_meta, dict) else {}
            raw_page = row.get("page_number")
            page_number = int(raw_page) if raw_page is not None else None
            page_numbers = _extract_page_numbers(page_number, metadata)

            results.append(
                RetrievedChunk(
                    document_id=doc_id,
                    file_name=str(row["file_name"]),
                    chunk_index=chunk_index,
                    content=str(row["content"]),
                    page_number=page_number,
                    page_numbers=page_numbers,
                    similarity=similarity,
                    metadata=metadata,
                )
            )
            if len(results) >= validated_k:
                break

        results.sort(key=lambda item: item.similarity, reverse=True)
        return results
