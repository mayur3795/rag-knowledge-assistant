"""Unit tests for authenticated user-scoped DocumentRepository."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from src.database import DatabaseConnectionError
from src.models.auth import AuthSession, UserProfile
from src.models.document import DocumentChunk
from src.repositories.document_repository import (
    DocumentPersistenceError,
    DocumentRepository,
)
from src.services.auth_service import AccountDisabledError, AuthenticationError, AuthorizationError


def _make_session(user_id: str = "11111111-1111-1111-1111-111111111111", *, active: bool = True) -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token="jwt-token-user-a",
        refresh_token="refresh-a",
        expires_at=9999999999,
        user_id=user_id,
        email="alice@example.com",
        profile=UserProfile(
            id=user_id,
            email="alice@example.com",
            full_name="Alice",
            role="user",
            is_active=active,
            created_at=now,
            updated_at=now,
        ),
    )


def _sample_chunks(count: int = 2) -> list[DocumentChunk]:
    return [
        DocumentChunk(
            chunk_index=i,
            content=f"Chunk content {i}",
            page_number=i + 1,
            metadata={"page_numbers": [i + 1]},
        )
        for i in range(count)
    ]


def _sample_embeddings(count: int = 2, dim: int = 384) -> list[list[float]]:
    return [[0.01] * dim for _ in range(count)]


class TestDocumentRepository(unittest.TestCase):
    """Tests for `DocumentRepository` using mocked `SupabaseRestClient`."""

    def test_save_document_with_chunks_via_rls_rpc(self) -> None:
        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = [
            {
                "id": "22222222-2222-2222-2222-222222222222",
                "user_id": "11111111-1111-1111-1111-111111111111",
                "file_name": "guide.pdf",
                "file_type": "pdf",
                "file_size": 1234,
                "status": "completed",
                "created_at": now.isoformat(),
                "chunk_count": 2,
            }
        ]

        repo = DocumentRepository(rest_client=mock_rest)
        session = _make_session()
        record = repo.save_document_with_chunks(
            session,
            file_name="guide.pdf",
            file_type="pdf",
            file_size=1234,
            chunks=_sample_chunks(2),
            embeddings=_sample_embeddings(2),
        )

        mock_rest.rpc.assert_called_once()
        args = mock_rest.rpc.call_args[0]
        self.assertEqual(args[0], "jwt-token-user-a")
        self.assertEqual(args[1], "ingest_document_with_chunks")
        self.assertEqual(record.id, "22222222-2222-2222-2222-222222222222")
        self.assertEqual(record.status, "completed")
        self.assertEqual(record.chunk_count, 2)

    def test_unauthenticated_or_disabled_rejected(self) -> None:
        repo = DocumentRepository(rest_client=MagicMock())
        with self.assertRaises(AuthenticationError):
            repo.list_documents(None)
        with self.assertRaises(AccountDisabledError):
            repo.list_documents(_make_session(active=False))

    def test_save_propagates_connection_and_authorization_errors(self) -> None:
        mock_rest = MagicMock()
        mock_rest.rpc.side_effect = DatabaseConnectionError("connection failed")
        repo = DocumentRepository(rest_client=mock_rest)
        with self.assertRaises(DatabaseConnectionError):
            repo.save_document_with_chunks(
                _make_session(),
                file_name="guide.txt",
                file_type="txt",
                file_size=10,
                chunks=_sample_chunks(1),
                embeddings=_sample_embeddings(1),
            )

        mock_rest.rpc.side_effect = AuthorizationError("RLS denied")
        with self.assertRaises(AuthorizationError):
            repo.save_document_with_chunks(
                _make_session(),
                file_name="guide.txt",
                file_type="txt",
                file_size=10,
                chunks=_sample_chunks(1),
                embeddings=_sample_embeddings(1),
            )

        mock_rest.rpc.side_effect = RuntimeError("HTTP 500")
        with self.assertRaises(DocumentPersistenceError):
            repo.save_document_with_chunks(
                _make_session(),
                file_name="guide.txt",
                file_type="txt",
                file_size=10,
                chunks=_sample_chunks(1),
                embeddings=_sample_embeddings(1),
            )

    def test_validation_rejects_mismatched_counts_dimensions_and_bad_uuid(self) -> None:
        repo = DocumentRepository(rest_client=MagicMock())
        session = _make_session()
        with self.assertRaises(DocumentPersistenceError):
            repo.save_document_with_chunks(
                session, file_name="a.txt", file_type="txt", file_size=10, chunks=[], embeddings=[]
            )
        with self.assertRaises(DocumentPersistenceError):
            repo.save_document_with_chunks(
                session,
                file_name="a.txt",
                file_type="txt",
                file_size=10,
                chunks=_sample_chunks(2),
                embeddings=_sample_embeddings(1),
            )
        with self.assertRaises(DocumentPersistenceError):
            repo.save_document_with_chunks(
                session,
                file_name="a.txt",
                file_type="txt",
                file_size=10,
                chunks=_sample_chunks(1),
                embeddings=_sample_embeddings(1, dim=128),
            )
        with self.assertRaises(DocumentPersistenceError):
            repo.get_document(session, "1' OR '1'='1")
        with self.assertRaises(DocumentPersistenceError):
            repo.delete_document(session, "not-a-uuid")

    def test_list_find_get_and_delete_documents(self) -> None:
        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        doc_uuid = "22222222-2222-2222-2222-222222222222"
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = [
            {
                "id": doc_uuid,
                "file_name": "a.pdf",
                "file_type": "pdf",
                "file_size": 100,
                "status": "completed",
                "created_at": now.isoformat(),
                "chunk_count": 3,
            }
        ]
        mock_rest.request.side_effect = [
            [
                {
                    "id": doc_uuid,
                    "file_name": "a.pdf",
                    "file_type": "pdf",
                    "file_size": 100,
                    "status": "completed",
                    "created_at": now.isoformat(),
                }
            ],
            [{"id": doc_uuid}],
            [],
        ]

        repo = DocumentRepository(rest_client=mock_rest)
        session = _make_session()
        docs = repo.list_documents(session)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].chunk_count, 3)

        found = repo.find_completed_document(session, "a.pdf", 100)
        self.assertIsNotNone(found)
        self.assertEqual(found.id, doc_uuid)

        got = repo.get_document(session, doc_uuid)
        self.assertIsNotNone(got)
        self.assertTrue(repo.delete_document(session, doc_uuid))
        self.assertFalse(repo.delete_document(session, doc_uuid))


if __name__ == "__main__":
    unittest.main()
