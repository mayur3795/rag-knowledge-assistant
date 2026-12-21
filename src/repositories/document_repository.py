"""Authenticated user-scoped Supabase persistence for documents and vector chunks."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from src.config import DEFAULT_CHUNK_BATCH_SIZE
from src.exceptions import DatabaseError, generate_correlation_id
from src.models.auth import AuthSession
from src.models.document import DocumentChunk, DocumentRecord
from src.repositories.supabase_rest import SupabaseRestClient
from src.services.auth_service import (
    AccountDisabledError,
    AuthenticationError,
    AuthorizationError,
)


logger = logging.getLogger(__name__)


class DocumentPersistenceError(DatabaseError):
    """Raised when persisting, listing, or deleting documents in Supabase fails."""


def _require_valid_session(auth_session: AuthSession | None) -> AuthSession:
    if auth_session is None or not isinstance(auth_session, AuthSession):
        raise AuthenticationError("Authentication required. Please sign in.")
    if not auth_session.access_token or not auth_session.access_token.strip():
        raise AuthenticationError("Authentication required: missing access token.")
    if auth_session.profile is not None and not auth_session.profile.is_active:
        raise AccountDisabledError("Disabled user accounts cannot access documents.")
    return auth_session


def _validate_uuid(raw_id: str, field_name: str = "document_id") -> str:
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise DocumentPersistenceError(f"Invalid {field_name}: must be a valid UUID.")
    try:
        return str(uuid.UUID(raw_id.strip()))
    except ValueError as exc:
        raise DocumentPersistenceError(f"Invalid {field_name}: must be a valid UUID.") from exc


def _parse_created_at(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise DocumentPersistenceError("Invalid timestamp returned by Supabase.")


def _vector_literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(val)) for val in embedding) + "]"


def _row_to_record(row: dict[str, Any]) -> DocumentRecord:
    return DocumentRecord(
        id=str(row["id"]),
        file_name=str(row["file_name"]),
        file_type=str(row["file_type"]),
        file_size=int(row["file_size"]) if row.get("file_size") is not None else None,
        status=str(row["status"]),
        created_at=_parse_created_at(row["created_at"]),
        chunk_count=int(row.get("chunk_count") or 0),
    )


class DocumentRepository:
    """User-scoped repository executing PostgREST & RPC calls under the user's JWT."""

    def __init__(
        self,
        rest_client: SupabaseRestClient | None = None,
        *,
        expected_dimension: int = 384,
        chunk_batch_size: int = DEFAULT_CHUNK_BATCH_SIZE,
    ) -> None:
        if chunk_batch_size < 1 or chunk_batch_size > 500:
            raise ValueError("chunk_batch_size must be between 1 and 500.")
        self._rest = rest_client or SupabaseRestClient()
        self._expected_dimension = expected_dimension
        self._chunk_batch_size = chunk_batch_size

    def _validate_chunks_and_embeddings(
        self,
        chunks: Sequence[DocumentChunk],
        embeddings: Sequence[Sequence[float]],
    ) -> None:
        if not chunks:
            raise DocumentPersistenceError("Cannot persist a document with zero chunks.")
        if len(chunks) != len(embeddings):
            raise DocumentPersistenceError(
                f"Chunk/embedding count mismatch: {len(chunks)} chunks vs {len(embeddings)} embeddings."
            )
        for idx, vector in enumerate(embeddings):
            if len(vector) != self._expected_dimension:
                raise DocumentPersistenceError(
                    f"Invalid embedding dimension at chunk {idx}: "
                    f"expected {self._expected_dimension}, got {len(vector)}."
                )

    def find_completed_document(
        self,
        auth_session: AuthSession | None,
        file_name: str,
        file_size: int,
    ) -> DocumentRecord | None:
        """Return the latest completed document owned by the current user matching name & size.

        Executes a targeted RLS-enforced PostgREST lookup backed by `idx_documents_user_dedup`
        so duplicate checks never aggregate chunk counts or miss matches beyond 100 documents.
        Note: `(file_name, file_size)` preserves the existing duplicate definition; SHA-256
        content hashing is recommended as a separate backward-compatible enhancement.
        """
        session = _require_valid_session(auth_session)
        if not isinstance(file_name, str) or not file_name.strip():
            return None
        if isinstance(file_size, bool) or not isinstance(file_size, int) or file_size <= 0:
            return None

        try:
            rows = self._rest.request(
                session.access_token,
                "GET",
                "documents",
                params={
                    "file_name": f"eq.{file_name}",
                    "file_size": f"eq.{file_size}",
                    "status": "eq.completed",
                    "select": "id,file_name,file_type,file_size,status,created_at",
                    "order": "created_at.desc,id.desc",
                    "limit": "1",
                },
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed to check for duplicate document ({type(exc).__name__}).",
                operation="find_completed_document",
                correlation_id=cid,
            ) from exc

        if not isinstance(rows, list) or not rows:
            return None
        return _row_to_record(rows[0])

    def save_document_with_chunks(
        self,
        auth_session: AuthSession | None,
        *,
        file_name: str,
        file_type: str,
        file_size: int,
        chunks: Sequence[DocumentChunk],
        embeddings: Sequence[Sequence[float]],
    ) -> DocumentRecord:
        """Persist document metadata and chunks atomically via RLS-enforced RPC."""
        session = _require_valid_session(auth_session)
        self._validate_chunks_and_embeddings(chunks, embeddings)

        chunks_payload = [
            {
                "chunk_index": chunk.chunk_index,
                "content": chunk.content,
                "page_number": chunk.page_number,
                "embedding": _vector_literal(embedding),
                "metadata": dict(chunk.metadata),
            }
            for chunk, embedding in zip(chunks, embeddings)
        ]

        # Single atomic RPC when all chunks fit in one batch (<= chunk_batch_size).
        if len(chunks_payload) <= self._chunk_batch_size:
            try:
                rows = self._rest.rpc(
                    session.access_token,
                    "ingest_document_with_chunks",
                    {
                        "p_file_name": file_name,
                        "p_file_type": file_type,
                        "p_file_size": file_size,
                        "p_chunks": chunks_payload,
                    },
                )
            except (AuthenticationError, AuthorizationError, DatabaseError):
                raise
            except RuntimeError as exc:
                cid = generate_correlation_id()
                raise DocumentPersistenceError(
                    f"Failed to persist document and chunks ({type(exc).__name__}).",
                    operation="save_document_with_chunks",
                    correlation_id=cid,
                ) from exc

            if not isinstance(rows, list) or not rows:
                raise DocumentPersistenceError("Database RPC returned no created document record.")
            return _row_to_record(rows[0])

        # Batched ingestion for larger documents with automatic RLS cleanup on partial failure.
        doc_id: str | None = None
        try:
            begin_rows = self._rest.rpc(
                session.access_token,
                "begin_document_ingestion",
                {
                    "p_file_name": file_name,
                    "p_file_type": file_type,
                    "p_file_size": file_size,
                },
            )
            if not isinstance(begin_rows, list) or not begin_rows or not begin_rows[0].get("id"):
                raise DocumentPersistenceError("Failed to initialize batched document ingestion.")
            doc_id = str(begin_rows[0]["id"])

            for start in range(0, len(chunks_payload), self._chunk_batch_size):
                batch = chunks_payload[start : start + self._chunk_batch_size]
                self._rest.rpc(
                    session.access_token,
                    "append_document_chunks_batch",
                    {"p_document_id": doc_id, "p_chunks": batch},
                )

            done_rows = self._rest.rpc(
                session.access_token,
                "complete_document_ingestion",
                {"p_document_id": doc_id},
            )
            if not isinstance(done_rows, list) or not done_rows:
                raise DocumentPersistenceError("Failed to finalize batched document ingestion.")
            return _row_to_record(done_rows[0])
        except Exception as exc:
            if doc_id is not None:
                try:
                    self.delete_document(session, doc_id)
                except Exception as cleanup_exc:  # noqa: BLE001
                    logger.warning(
                        "Failed best-effort cleanup for incomplete document_id=%s (%s).",
                        doc_id,
                        type(cleanup_exc).__name__,
                    )
            if isinstance(exc, (AuthenticationError, AuthorizationError, DatabaseError)):
                raise
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed during batched document ingestion ({type(exc).__name__}).",
                operation="save_document_with_chunks",
                correlation_id=cid,
            ) from exc

    def list_documents(
        self,
        auth_session: AuthSession | None,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[DocumentRecord]:
        """List only the authenticated user's documents ordered newest first."""
        session = _require_valid_session(auth_session)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer.")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer.")

        payload: dict[str, int] = {"p_limit": limit}
        if offset > 0:
            payload["p_offset"] = offset

        try:
            rows = self._rest.rpc(
                session.access_token,
                "list_user_documents",
                payload,
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed to load user documents ({type(exc).__name__}).",
                operation="list_user_documents",
                correlation_id=cid,
            ) from exc

        if not isinstance(rows, list):
            return []
        return [_row_to_record(row) for row in rows]

    def cleanup_stale_processing_documents(
        self,
        auth_session: AuthSession | None,
        *,
        max_age_minutes: int = 15,
    ) -> int:
        """Delete stale caller-owned `'processing'` documents from interrupted batch uploads."""
        session = _require_valid_session(auth_session)
        if (
            isinstance(max_age_minutes, bool)
            or not isinstance(max_age_minutes, int)
            or max_age_minutes < 1
            or max_age_minutes > 1440
        ):
            raise ValueError("max_age_minutes must be between 1 and 1440.")

        try:
            result = self._rest.rpc(
                session.access_token,
                "cleanup_stale_processing_documents",
                {"p_max_age_minutes": max_age_minutes},
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed to clean up interrupted document uploads ({type(exc).__name__}).",
                operation="cleanup_stale_processing_documents",
                correlation_id=cid,
            ) from exc

        return int(result) if isinstance(result, int) else 0

    def get_document(
        self,
        auth_session: AuthSession | None,
        document_id: str,
    ) -> DocumentRecord | None:
        """Fetch a single document owned by the authenticated user, or None if unauthorized."""
        session = _require_valid_session(auth_session)
        clean_id = _validate_uuid(document_id)

        try:
            rows = self._rest.request(
                session.access_token,
                "GET",
                "documents",
                params={
                    "id": f"eq.{clean_id}",
                    "select": "id,file_name,file_type,file_size,status,created_at",
                    "limit": "1",
                },
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed to retrieve document ({type(exc).__name__}).",
                operation="get_document",
                correlation_id=cid,
            ) from exc

        if not isinstance(rows, list) or not rows:
            return None
        return _row_to_record(rows[0])

    def get_document_chunks(
        self,
        auth_session: AuthSession | None,
        document_id: str,
    ) -> list[dict[str, Any]]:
        """Fetch ordered chunks for a caller-owned document under strict RLS (no embeddings)."""
        session = _require_valid_session(auth_session)
        clean_id = _validate_uuid(document_id)

        try:
            rows = self._rest.request(
                session.access_token,
                "GET",
                "document_chunks",
                params={
                    "document_id": f"eq.{clean_id}",
                    "select": "chunk_index,content,page_number,metadata",
                    "order": "chunk_index.asc",
                    "limit": "2000",
                },
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed to retrieve document chunks ({type(exc).__name__}).",
                operation="get_document_chunks",
                correlation_id=cid,
            ) from exc

        if not isinstance(rows, list):
            return []
        return [
            {
                "chunk_index": int(r.get("chunk_index", 0)),
                "content": str(r.get("content", "")),
                "page_number": int(r["page_number"]) if r.get("page_number") is not None else None,
                "metadata": dict(r["metadata"]) if isinstance(r.get("metadata"), dict) else {},
            }
            for r in rows
            if isinstance(r, dict)
        ]

    def delete_document(
        self,
        auth_session: AuthSession | None,
        document_id: str,
    ) -> bool:
        """Delete a document owned by the authenticated user (RLS prevents cross-user deletes)."""
        session = _require_valid_session(auth_session)
        clean_id = _validate_uuid(document_id)

        try:
            rows = self._rest.request(
                session.access_token,
                "DELETE",
                "documents",
                params={"id": f"eq.{clean_id}"},
                extra_headers={"Prefer": "return=representation"},
            )
        except (AuthenticationError, AuthorizationError, DatabaseError):
            raise
        except RuntimeError as exc:
            cid = generate_correlation_id()
            raise DocumentPersistenceError(
                f"Failed to delete document ({type(exc).__name__}).",
                operation="delete_document",
                correlation_id=cid,
            ) from exc

        return isinstance(rows, list) and len(rows) > 0
