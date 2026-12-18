"""Unit tests for authenticated end-to-end document ingestion orchestration."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pymupdf

from src.database import DatabaseConnectionError
from src.models.auth import AuthSession, UserProfile
from src.models.document import DocumentRecord
from src.repositories.document_repository import DocumentPersistenceError
from src.services.auth_service import AuthenticationError
from src.services.chunking_service import ChunkingConfig
from src.services.embedding_service import EmbeddingError
from src.services.ingestion_service import IngestionService


def _make_session() -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token="jwt-token",
        refresh_token="refresh-token",
        expires_at=9999999999,
        user_id="11111111-1111-1111-1111-111111111111",
        email="alice@example.com",
        profile=UserProfile(
            id="11111111-1111-1111-1111-111111111111",
            email="alice@example.com",
            full_name="Alice",
            role="user",
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    )


def _make_sample_pdf() -> bytes:
    doc = pymupdf.open()
    try:
        p1 = doc.new_page()
        p1.insert_text((72, 72), "Page one introduces the Mini Knowledge AI system.")
        p2 = doc.new_page()
        p2.insert_text((72, 72), "Page two describes vector embeddings with pgvector.")
        return doc.tobytes()
    finally:
        doc.close()


def _mock_embedding_service(dim: int = 384) -> MagicMock:
    svc = MagicMock()
    svc.expected_dimension = dim
    svc.embed_texts.side_effect = lambda texts: [[0.02] * dim for _ in texts]
    return svc


def _mock_repository(existing: DocumentRecord | None = None) -> MagicMock:
    repo = MagicMock()
    repo.find_completed_document.return_value = existing
    repo.save_document_with_chunks.side_effect = lambda session, **kwargs: DocumentRecord(
        id="22222222-2222-2222-2222-222222222222",
        file_name=kwargs["file_name"],
        file_type=kwargs["file_type"],
        file_size=kwargs["file_size"],
        status="completed",
        created_at=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
        chunk_count=len(kwargs["chunks"]),
    )
    return repo


def _pass_auth(session: AuthSession | None) -> AuthSession:
    if session is None:
        raise AuthenticationError("Authentication required.")
    return session


class TestIngestionService(unittest.TestCase):
    """Positive and negative end-to-end tests for `IngestionService`."""

    def test_unauthenticated_ingestion_rejected(self) -> None:
        service = IngestionService(
            embedding_service=_mock_embedding_service(),
            repository=_mock_repository(),
            auth_validator=_pass_auth,
        )
        with self.assertRaises(AuthenticationError):
            service.ingest_document("notes.txt", b"hello")

    def test_successful_txt_ingestion_workflow(self) -> None:
        repo = _mock_repository()
        emb = _mock_embedding_service()
        service = IngestionService(
            embedding_service=emb,
            repository=repo,
            auth_validator=_pass_auth,
            chunking_config=ChunkingConfig(chunk_size=100, chunk_overlap=20),
        )

        result = service.ingest_document(
            "notes.txt",
            b"Mini Knowledge AI processes local text documents safely.",
            auth_session=_make_session(),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.document_id, "22222222-2222-2222-2222-222222222222")
        self.assertEqual(result.file_name, "notes.txt")
        self.assertEqual(result.page_count, 1)
        self.assertEqual(result.chunk_count, 1)
        self.assertEqual(result.embedding_dimension, 384)
        self.assertFalse(result.is_duplicate)
        self.assertIsNone(result.error_message)
        repo.save_document_with_chunks.assert_called_once()

    def test_successful_pdf_ingestion_workflow(self) -> None:
        repo = _mock_repository()
        emb = _mock_embedding_service()
        service = IngestionService(
            embedding_service=emb,
            repository=repo,
            auth_validator=_pass_auth,
            chunking_config=ChunkingConfig(chunk_size=100, chunk_overlap=20),
        )

        result = service.ingest_document(
            "manual.pdf",
            _make_sample_pdf(),
            auth_session=_make_session(),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.page_count, 2)
        self.assertGreaterEqual(result.chunk_count, 1)
        self.assertEqual(result.embedding_dimension, 384)

    def test_duplicate_upload_skipped_by_default(self) -> None:
        existing = DocumentRecord(
            id="existing-uuid",
            file_name="notes.txt",
            file_type="txt",
            file_size=15,
            status="completed",
            created_at=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            chunk_count=2,
        )
        repo = _mock_repository(existing=existing)
        emb = _mock_embedding_service()
        service = IngestionService(
            embedding_service=emb,
            repository=repo,
            auth_validator=_pass_auth,
        )

        result = service.ingest_document(
            "notes.txt",
            b"hello world!!!!",
            auth_session=_make_session(),
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.is_duplicate)
        self.assertEqual(result.document_id, "existing-uuid")
        emb.embed_texts.assert_not_called()
        repo.save_document_with_chunks.assert_not_called()

    def test_negative_validation_and_pipeline_failures(self) -> None:
        repo = _mock_repository()
        emb = _mock_embedding_service()
        service = IngestionService(
            embedding_service=emb,
            repository=repo,
            auth_validator=_pass_auth,
            max_file_size_bytes=512,
        )
        session = _make_session()

        res_ext = service.ingest_document("file.csv", b"a,b\n1,2", auth_session=session)
        self.assertEqual(res_ext.status, "failed")
        self.assertIn("Unsupported file type", res_ext.error_message or "")

        res_empty = service.ingest_document("empty.txt", b"", auth_session=session)
        self.assertEqual(res_empty.status, "failed")
        self.assertIn("empty", (res_empty.error_message or "").lower())

        res_big = service.ingest_document("big.txt", b"x" * 1024, auth_session=session)
        self.assertEqual(res_big.status, "failed")
        self.assertIn("maximum allowed size", res_big.error_message or "")

    def test_embedding_failure_returns_failed_result(self) -> None:
        repo = _mock_repository()
        emb = _mock_embedding_service()
        emb.embed_texts.side_effect = EmbeddingError("Embedding failure")
        service = IngestionService(
            embedding_service=emb,
            repository=repo,
            auth_validator=_pass_auth,
        )

        result = service.ingest_document(
            "doc.txt",
            b"Valid text content.",
            auth_session=_make_session(),
        )
        self.assertEqual(result.status, "failed")
        self.assertIn("Embedding failure", result.error_message or "")
        repo.save_document_with_chunks.assert_not_called()

    def test_database_connection_and_persistence_failures(self) -> None:
        emb = _mock_embedding_service()
        session = _make_session()

        repo_conn_err = _mock_repository()
        repo_conn_err.save_document_with_chunks.side_effect = DatabaseConnectionError(
            "Unable to connect"
        )
        svc1 = IngestionService(
            embedding_service=emb,
            repository=repo_conn_err,
            auth_validator=_pass_auth,
        )
        r1 = svc1.ingest_document("doc.txt", b"Valid text content.", auth_session=session)
        self.assertEqual(r1.status, "failed")
        self.assertIn("Unable to connect", r1.error_message or "")

        repo_persist_err = _mock_repository()
        repo_persist_err.save_document_with_chunks.side_effect = DocumentPersistenceError(
            "Transaction rolled back"
        )
        svc2 = IngestionService(
            embedding_service=emb,
            repository=repo_persist_err,
            auth_validator=_pass_auth,
        )
        r2 = svc2.ingest_document("doc.txt", b"Valid text content.", auth_session=session)
        self.assertEqual(r2.status, "failed")
        self.assertIn("rolled back", r2.error_message or "")


if __name__ == "__main__":
    unittest.main()
