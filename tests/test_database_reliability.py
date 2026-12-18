"""Stage 9.4 tests for paginated listing, stale processing recovery, and DB validation."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from src.models.auth import AuthSession, UserProfile
from src.repositories.document_repository import DocumentRepository
from src.services.auth_service import AccountDisabledError, AuthenticationError


def _make_session(*, active: bool = True) -> AuthSession:
    now = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token="jwt-token",
        refresh_token="ref-token",
        expires_at=9999999999,
        user_id="11111111-1111-1111-1111-111111111111",
        email="alice@example.com",
        profile=UserProfile(
            id="11111111-1111-1111-1111-111111111111",
            email="alice@example.com",
            full_name="Alice",
            role="user",
            is_active=active,
            created_at=now,
            updated_at=now,
        ),
    )


class TestDatabaseReliability(unittest.TestCase):
    """Positive and negative Stage 9.4 tests for pagination and interrupted-upload recovery."""

    def test_list_documents_pagination_validation_and_offset(self) -> None:
        now = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc).isoformat()
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = [
            {
                "id": "doc-2",
                "file_name": "page2.pdf",
                "file_type": "pdf",
                "file_size": 512,
                "status": "completed",
                "created_at": now,
                "chunk_count": 3,
            }
        ]
        repo = DocumentRepository(rest_client=mock_rest)
        sess = _make_session()

        docs = repo.list_documents(sess, limit=10, offset=20)
        self.assertEqual(len(docs), 1)
        mock_rest.rpc.assert_called_once_with(
            "jwt-token",
            "list_user_documents",
            {"p_limit": 10, "p_offset": 20},
        )

        with self.assertRaises(ValueError):
            repo.list_documents(sess, limit=10, offset=-1)
        with self.assertRaises(ValueError):
            repo.list_documents(sess, limit=10, offset=True)  # type: ignore[arg-type]

    def test_cleanup_stale_processing_documents_positive_and_negative(self) -> None:
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = 2
        repo = DocumentRepository(rest_client=mock_rest)
        sess = _make_session()

        cleaned = repo.cleanup_stale_processing_documents(sess, max_age_minutes=15)
        self.assertEqual(cleaned, 2)
        mock_rest.rpc.assert_called_once_with(
            "jwt-token",
            "cleanup_stale_processing_documents",
            {"p_max_age_minutes": 15},
        )

        with self.assertRaises(ValueError):
            repo.cleanup_stale_processing_documents(sess, max_age_minutes=0)
        with self.assertRaises(ValueError):
            repo.cleanup_stale_processing_documents(sess, max_age_minutes=2000)
        with self.assertRaises(AuthenticationError):
            repo.cleanup_stale_processing_documents(None)
        with self.assertRaises(AccountDisabledError):
            repo.cleanup_stale_processing_documents(_make_session(active=False))


if __name__ == "__main__":
    unittest.main()
