"""Unit tests for authenticated user-scoped RetrievalRepository."""

from __future__ import annotations

import math
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from src.database import DatabaseConnectionError
from src.models.auth import AuthSession, UserProfile
from src.models.retrieval import RetrievalValidationError
from src.repositories.retrieval_repository import (
    RetrievalPersistenceError,
    RetrievalRepository,
)
from src.services.auth_service import AccountDisabledError, AuthenticationError, AuthorizationError


def _make_session(*, active: bool = True) -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token="jwt-token-user-a",
        refresh_token="refresh-a",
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


class TestRetrievalRepository(unittest.TestCase):
    """Tests for `RetrievalRepository.search_similar_chunks`."""

    def test_search_returns_ranked_chunks_with_source_metadata(self) -> None:
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = [
            {
                "document_id": "doc-1",
                "file_name": "guide.pdf",
                "chunk_index": 2,
                "content": "Vector databases store embeddings.",
                "page_number": 3,
                "metadata": {"page_numbers": [3, 4]},
                "cosine_distance": 0.15,
            },
            {
                "document_id": "doc-2",
                "file_name": "notes.txt",
                "chunk_index": 0,
                "content": "Plain text note without page info.",
                "page_number": None,
                "metadata": {},
                "cosine_distance": 0.40,
            },
        ]

        repo = RetrievalRepository(rest_client=mock_rest)
        results = repo.search_similar_chunks(
            _make_session(),
            [0.01] * 384,
            top_k=3,
            similarity_threshold=0.35,
        )

        mock_rest.rpc.assert_called_once()
        token, fn_name, payload = mock_rest.rpc.call_args[0]
        self.assertEqual(token, "jwt-token-user-a")
        self.assertEqual(fn_name, "match_document_chunks")
        self.assertEqual(payload["match_count"], 3)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].file_name, "guide.pdf")
        self.assertEqual(results[0].page_numbers, [3, 4])
        self.assertAlmostEqual(results[0].similarity, 0.85, places=6)
        self.assertIsNone(results[1].page_number)
        self.assertEqual(results[1].page_numbers, [])

    def test_filters_below_threshold_and_deduplicates_chunks(self) -> None:
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = [
            {"document_id": "d1", "file_name": "a.pdf", "chunk_index": 0, "content": "Best match", "page_number": 1, "metadata": {"page_numbers": [1]}, "cosine_distance": 0.20},
            {"document_id": "d1", "file_name": "a.pdf", "chunk_index": 0, "content": "Duplicate", "page_number": 1, "metadata": {"page_numbers": [1]}, "cosine_distance": 0.20},
            {"document_id": "d2", "file_name": "b.pdf", "chunk_index": 1, "content": "Weak", "page_number": 2, "metadata": {"page_numbers": [2]}, "cosine_distance": 0.80},
        ]
        repo = RetrievalRepository(rest_client=mock_rest)
        results = repo.search_similar_chunks(_make_session(), [0.01] * 384, top_k=3, similarity_threshold=0.35)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].content, "Best match")

    def test_handles_empty_results_and_unauthenticated_rejection(self) -> None:
        mock_rest = MagicMock()
        mock_rest.rpc.return_value = []
        repo = RetrievalRepository(rest_client=mock_rest)
        self.assertEqual(repo.search_similar_chunks(_make_session(), [0.01] * 384), [])

        with self.assertRaises(AuthenticationError):
            repo.search_similar_chunks(None, [0.01] * 384)
        with self.assertRaises(AccountDisabledError):
            repo.search_similar_chunks(_make_session(active=False), [0.01] * 384)

    def test_rejects_invalid_query_vector_and_parameters(self) -> None:
        repo = RetrievalRepository(rest_client=MagicMock())
        session = _make_session()

        with self.assertRaises(RetrievalValidationError):
            repo.search_similar_chunks(session, [0.01] * 128)
        with self.assertRaises(RetrievalValidationError):
            repo.search_similar_chunks(session, [math.nan] + [0.01] * 383)
        with self.assertRaises(RetrievalValidationError):
            repo.search_similar_chunks(session, [0.01] * 384, top_k=0)
        with self.assertRaises(RetrievalValidationError):
            repo.search_similar_chunks(session, [0.01] * 384, top_k=11)
        with self.assertRaises(RetrievalValidationError):
            repo.search_similar_chunks(session, [0.01] * 384, similarity_threshold=1.5)
        with self.assertRaises(RetrievalValidationError):
            repo.search_similar_chunks(session, [0.01] * 384, document_id="1' OR '1'='1")

    def test_database_and_auth_errors_handled_safely(self) -> None:
        mock_rest = MagicMock()
        mock_rest.rpc.side_effect = DatabaseConnectionError("connection failed")
        repo = RetrievalRepository(rest_client=mock_rest)
        with self.assertRaises(DatabaseConnectionError):
            repo.search_similar_chunks(_make_session(), [0.01] * 384)

        mock_rest.rpc.side_effect = AuthorizationError("RLS denied")
        with self.assertRaises(AuthorizationError):
            repo.search_similar_chunks(_make_session(), [0.01] * 384)

        mock_rest.rpc.side_effect = RuntimeError("query error")
        with self.assertRaises(RetrievalPersistenceError):
            repo.search_similar_chunks(_make_session(), [0.01] * 384)


if __name__ == "__main__":
    unittest.main()
