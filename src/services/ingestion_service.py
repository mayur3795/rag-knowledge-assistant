"""End-to-end authenticated document ingestion orchestrator."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from src.config import ConfigurationError, ResourceLimitsConfig, load_resource_limits_config
from src.exceptions import DatabaseError, generate_correlation_id
from src.observability import METRICS, sanitize_log_value
from src.models.auth import AuthSession
from src.models.document import DocumentRecord, IngestionResult
from src.repositories.document_repository import (
    DocumentPersistenceError,
    DocumentRepository,
)
from src.services.auth_service import (
    AuthenticationError,
    AuthorizationError,
    AuthService,
)
from src.services.chunking_service import ChunkingConfig, ChunkingError, chunk_document
from src.services.document_extractor import (
    DocumentValidationError,
    extract_validated_document,
    validate_uploaded_file,
)
from src.services.embedding_service import EmbeddingError, EmbeddingService
from src.services.text_processor import clean_extracted_document

logger = logging.getLogger(__name__)


class IngestionService:
    """Coordinates auth validation, extraction, cleaning, chunking, embedding, and DB writes."""

    def __init__(
        self,
        *,
        embedding_service: EmbeddingService | None = None,
        repository: DocumentRepository | None = None,
        auth_service: AuthService | None = None,
        auth_validator: Callable[[AuthSession | None], AuthSession] | None = None,
        chunking_config: ChunkingConfig | None = None,
        max_file_size_bytes: int | None = None,
        resource_limits: ResourceLimitsConfig | None = None,
        graph_ingestion_service: object | None = None,
        graph_deletion_service: object | None = None,
    ) -> None:
        self.resource_limits = resource_limits or load_resource_limits_config(load_env=False)
        self.embedding_service = embedding_service or EmbeddingService()
        self.repository = repository or DocumentRepository(
            expected_dimension=self.embedding_service.expected_dimension,
            chunk_batch_size=self.resource_limits.chunk_batch_size,
        )
        self._auth_service = auth_service
        self._auth_validator = auth_validator
        self.chunking_config = chunking_config or ChunkingConfig()
        self.max_file_size_bytes = (
            max_file_size_bytes
            if max_file_size_bytes is not None
            else self.resource_limits.max_upload_size_bytes
        )
        self.max_txt_size_bytes = min(
            self.max_file_size_bytes,
            self.resource_limits.max_txt_size_bytes,
        )
        self._graph_ingestion_service = graph_ingestion_service
        self._graph_deletion_service = graph_deletion_service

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

    def list_user_documents(
        self,
        auth_session: AuthSession | None,
        *,
        limit: int = 50,
        offset: int = 0,
        verify_remote: bool = True,
    ) -> list[DocumentRecord]:
        """Return only the authenticated user's documents."""
        valid_session = self._validate_session(auth_session, verify_remote=verify_remote)
        return self.repository.list_documents(valid_session, limit=limit, offset=offset)

    def get_user_document(
        self,
        auth_session: AuthSession | None,
        document_id: str,
        *,
        verify_remote: bool = True,
    ) -> DocumentRecord | None:
        """Return a single document if owned by the authenticated user."""
        valid_session = self._validate_session(auth_session, verify_remote=verify_remote)
        return self.repository.get_document(valid_session, document_id)

    def get_user_document_chunks(
        self,
        auth_session: AuthSession | None,
        document_id: str,
        *,
        verify_remote: bool = True,
    ) -> list[dict]:
        """Return ordered chunks for a document if owned by the authenticated user (RLS)."""
        valid_session = self._validate_session(auth_session, verify_remote=verify_remote)
        return self.repository.get_document_chunks(valid_session, document_id)

    def delete_user_document(
        self,
        auth_session: AuthSession | None,
        document_id: str,
        *,
        verify_remote: bool = True,
    ) -> bool:
        """Delete a document only if owned by the authenticated user."""
        valid_session = self._validate_session(auth_session, verify_remote=verify_remote)
        deleted = self.repository.delete_document(valid_session, document_id)
        if deleted and self._graph_deletion_service is not None:
            try:
                self._graph_deletion_service.delete_document(  # type: ignore[attr-defined]
                    user_id=valid_session.user_id,
                    document_id=document_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Derived Neo4j cleanup failed after PG delete [user_id=%s doc_id=%s type=%s].",
                    valid_session.user_id,
                    document_id,
                    type(exc).__name__,
                )
        return deleted

    def ingest_document(
        self,
        file_name: str,
        file_bytes: bytes,
        *,
        auth_session: AuthSession | None = None,
        allow_duplicate: bool = False,
        verify_remote: bool = True,
    ) -> IngestionResult:
        """Execute the full authenticated ingestion pipeline and return a structured result."""
        started = time.perf_counter()
        cid = generate_correlation_id()
        safe_name = file_name
        file_type = ""
        file_size = len(file_bytes) if isinstance(file_bytes, (bytes, bytearray)) else 0
        page_count = 0
        chunk_count = 0
        embedding_dim = self.embedding_service.expected_dimension

        valid_session = self._validate_session(auth_session, verify_remote=verify_remote)
        METRICS.increment("uploads_total")

        try:
            safe_name, file_type = validate_uploaded_file(
                file_name,
                file_bytes,
                max_file_size_bytes=self.max_file_size_bytes,
                max_txt_size_bytes=self.max_txt_size_bytes,
            )

            if not allow_duplicate:
                existing = self.repository.find_completed_document(
                    valid_session,
                    safe_name,
                    file_size,
                )
                if existing is not None:
                    elapsed = round(time.perf_counter() - started, 3)
                    METRICS.increment("uploads_duplicate")
                    METRICS.record_timing("upload_total", elapsed * 1000.0)
                    logger.info(
                        "Duplicate ingestion skipped [cid=%s op=ingest_document user_id=%s file=%s existing_id=%s duration_ms=%.1f].",
                        cid,
                        valid_session.user_id,
                        sanitize_log_value(safe_name),
                        existing.id,
                        elapsed * 1000.0,
                    )
                    return IngestionResult(
                        document_id=existing.id,
                        file_name=existing.file_name,
                        file_type=existing.file_type,
                        file_size=existing.file_size or file_size,
                        page_count=0,
                        chunk_count=existing.chunk_count,
                        embedding_dimension=embedding_dim,
                        status="completed",
                        duration_seconds=elapsed,
                        is_duplicate=True,
                    )

            t_ext = time.perf_counter()
            extracted = extract_validated_document(
                safe_name,
                file_type,  # type: ignore[arg-type]
                file_bytes,
                max_pdf_pages=self.resource_limits.max_pdf_pages,
                max_extracted_chars=self.resource_limits.max_extracted_text_chars,
            )
            cleaned = clean_extracted_document(extracted)
            del extracted
            extraction_ms = round((time.perf_counter() - t_ext) * 1000.0, 2)
            METRICS.record_timing("extraction", extraction_ms)
            page_count = cleaned.page_count

            t_chunk = time.perf_counter()
            chunks = chunk_document(
                cleaned,
                self.chunking_config,
                max_chunks=self.resource_limits.max_chunks_per_document,
                max_chunk_chars=self.resource_limits.max_chunk_chars,
            )
            chunking_ms = round((time.perf_counter() - t_chunk) * 1000.0, 2)
            METRICS.record_timing("chunking", chunking_ms)
            saved_file_name = cleaned.file_name
            saved_file_type = cleaned.file_type
            saved_file_size = cleaned.file_size
            del cleaned
            chunk_count = len(chunks)

            t_emb = time.perf_counter()
            embeddings = self.embedding_service.embed_texts(
                [chunk.content for chunk in chunks]
            )
            embedding_ms = round((time.perf_counter() - t_emb) * 1000.0, 2)
            METRICS.record_timing("embedding", embedding_ms)
            embedding_dim = len(embeddings[0]) if embeddings else embedding_dim

            t_db = time.perf_counter()
            saved = self.repository.save_document_with_chunks(
                valid_session,
                file_name=saved_file_name,
                file_type=saved_file_type,
                file_size=saved_file_size,
                chunks=chunks,
                embeddings=embeddings,
            )
            persistence_ms = round((time.perf_counter() - t_db) * 1000.0, 2)
            METRICS.record_timing("persistence", persistence_ms)

            graph_status: str | None = None
            if self._graph_ingestion_service is not None:
                try:
                    g_summary = self._graph_ingestion_service.index_document_chunks(  # type: ignore[attr-defined]
                        user_id=valid_session.user_id,
                        document_id=saved.id,
                        file_name=saved.file_name,
                        chunks=chunks,
                        document_status="completed",
                    )
                    graph_status = getattr(g_summary, "status", None)
                except Exception as exc:  # noqa: BLE001
                    graph_status = "failed"
                    logger.warning(
                        "Derived graph indexing failed [cid=%s doc_id=%s type=%s]; PG ingestion preserved.",
                        cid,
                        saved.id,
                        type(exc).__name__,
                    )

            elapsed = round(time.perf_counter() - started, 3)
            METRICS.record_timing("upload_total", elapsed * 1000.0)
            logger.info(
                "Ingested document [cid=%s op=ingest_document user_id=%s doc_id=%s pages=%d chunks=%d "
                "extract_ms=%.1f chunk_ms=%.1f embed_ms=%.1f db_ms=%.1f graph=%s total_ms=%.1f].",
                cid,
                valid_session.user_id,
                saved.id,
                page_count,
                chunk_count,
                extraction_ms,
                chunking_ms,
                embedding_ms,
                persistence_ms,
                graph_status or "disabled",
                elapsed * 1000.0,
            )
            return IngestionResult(
                document_id=saved.id,
                file_name=saved.file_name,
                file_type=saved.file_type,
                file_size=saved.file_size or file_size,
                page_count=page_count,
                chunk_count=saved.chunk_count,
                embedding_dimension=embedding_dim,
                status="completed",
                duration_seconds=elapsed,
                is_duplicate=False,
                graph_status=graph_status,
            )

        except (AuthenticationError, AuthorizationError):
            raise
        except (
            DocumentValidationError,
            ChunkingError,
            EmbeddingError,
            ConfigurationError,
            DatabaseError,
            DocumentPersistenceError,
        ) as exc:
            elapsed = round(time.perf_counter() - started, 3)
            err_cid = getattr(exc, "correlation_id", None) or cid
            METRICS.increment("uploads_failed")
            METRICS.increment("errors_total")
            if "timeout" in type(exc).__name__.lower():
                METRICS.increment("timeouts_total")
            logger.warning(
                "Ingestion failed [cid=%s op=ingest_document user_id=%s file=%s type=%s duration_ms=%.1f]: %s",
                err_cid,
                valid_session.user_id,
                sanitize_log_value(safe_name),
                type(exc).__name__,
                elapsed * 1000.0,
                exc,
            )
            return IngestionResult(
                document_id=None,
                file_name=safe_name,
                file_type=file_type,
                file_size=file_size,
                page_count=page_count,
                chunk_count=chunk_count,
                embedding_dimension=embedding_dim,
                status="failed",
                duration_seconds=elapsed,
                error_message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = round(time.perf_counter() - started, 3)
            METRICS.increment("uploads_failed")
            METRICS.increment("errors_total")
            logger.exception(
                "Unexpected internal error during ingestion [cid=%s op=ingest_document user_id=%s type=%s duration_ms=%.1f].",
                cid,
                valid_session.user_id,
                type(exc).__name__,
                elapsed * 1000.0,
            )
            return IngestionResult(
                document_id=None,
                file_name=safe_name,
                file_type=file_type,
                file_size=file_size,
                page_count=page_count,
                chunk_count=chunk_count,
                embedding_dimension=embedding_dim,
                status="failed",
                duration_seconds=elapsed,
                error_message="An unexpected internal error occurred while processing the document.",
            )
