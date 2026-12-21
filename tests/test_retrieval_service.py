"""Unit tests for authenticated RetrievalService and retrieval models."""

from __future__ import annotations

import math
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from src.models.auth import AuthSession, UserProfile
from src.models.retrieval import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    RetrievalRequest,
    RetrievalValidationError,
    RetrievedChunk,
)
from src.services.auth_service import AuthenticationError
from src.services.embedding_service import EmbeddingError
from src.services.retrieval_service import RetrievalConfig, RetrievalService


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


def _pass_auth(session: AuthSession | None) -> AuthSession:
    if session is None:
        raise AuthenticationError("Authentication required.")
    return session


def _chunk(doc_id: str, file_name: str, idx: int, sim: float, pages: list[int] | None = None) -> RetrievedChunk:
    page_list = pages if pages is not None else [1]
    return RetrievedChunk(
        document_id=doc_id,
        file_name=file_name,
        chunk_index=idx,
        content=f"Content from {file_name} chunk {idx}",
        page_number=page_list[0] if page_list else None,
        page_numbers=page_list,
        similarity=sim,
        metadata={"page_numbers": page_list} if page_list else {},
    )


class TestRetrievalService(unittest.TestCase):
    """Positive and negative tests for `RetrievalService`."""

    def test_unauthenticated_retrieval_rejected(self) -> None:
        service = RetrievalService(
            embedding_service=MagicMock(),
            repository=MagicMock(),
            auth_validator=_pass_auth,
        )
        with self.assertRaises(AuthenticationError):
            service.retrieve("What is pgvector?")

    def test_retrieve_returns_structured_sorted_topk_results(self) -> None:
        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_emb.embed_query.return_value = [0.05] * 384

        mock_repo = MagicMock()
        mock_repo.search_similar_chunks.return_value = [
            _chunk("d2", "doc2.pdf", 1, 0.72, [2]),
            _chunk("d1", "doc1.pdf", 0, 0.91, [1, 2]),
            _chunk("d3", "doc3.pdf", 4, 0.65, [5]),
            _chunk("d4", "doc4.pdf", 0, 0.50, [1]),
        ]

        service = RetrievalService(
            embedding_service=mock_emb,
            repository=mock_repo,
            auth_validator=_pass_auth,
        )
        response = service.retrieve(
            "  What is pgvector?  ",
            auth_session=_make_session(),
            top_k=3,
            similarity_threshold=0.35,
        )

        mock_emb.embed_query.assert_called_once_with("What is pgvector?")
        mock_repo.search_similar_chunks.assert_called_once()
        self.assertEqual(response.query, "What is pgvector?")
        self.assertEqual(response.top_k, 3)
        self.assertEqual(response.similarity_threshold, 0.35)
        self.assertEqual(response.total_results, 3)
        self.assertTrue(response.has_results)
        self.assertEqual([r.similarity for r in response.results], [0.91, 0.72, 0.65])
        self.assertEqual(response.results[0].page_numbers, [1, 2])

    def test_retrieve_returns_empty_response_when_below_threshold(self) -> None:
        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_emb.embed_query.return_value = [0.05] * 384

        mock_repo = MagicMock()
        mock_repo.search_similar_chunks.return_value = [_chunk("d1", "doc1.pdf", 0, 0.25)]

        service = RetrievalService(
            embedding_service=mock_emb,
            repository=mock_repo,
            auth_validator=_pass_auth,
        )
        response = service.retrieve(
            "Unrelated query",
            auth_session=_make_session(),
            similarity_threshold=0.35,
        )

        self.assertEqual(response.total_results, 0)
        self.assertFalse(response.has_results)

    def test_retrieve_from_request_uses_defaults(self) -> None:
        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_emb.embed_query.return_value = [0.05] * 384

        mock_repo = MagicMock()
        mock_repo.search_similar_chunks.return_value = [_chunk("d1", "a.txt", 0, 0.80, [])]

        service = RetrievalService(
            embedding_service=mock_emb,
            repository=mock_repo,
            auth_validator=_pass_auth,
        )
        req = RetrievalRequest(query="Explain ingestion")
        res = service.retrieve_from_request(req, auth_session=_make_session())

        self.assertEqual(res.top_k, DEFAULT_TOP_K)
        self.assertEqual(res.similarity_threshold, DEFAULT_SIMILARITY_THRESHOLD)
        self.assertTrue(res.has_results)
        self.assertIsNone(res.results[0].page_number)

    def test_rejects_empty_or_invalid_inputs(self) -> None:
        service = RetrievalService(
            embedding_service=MagicMock(),
            repository=MagicMock(),
            auth_validator=_pass_auth,
        )
        session = _make_session()

        with self.assertRaises(RetrievalValidationError):
            service.retrieve("", auth_session=session)
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("   ", auth_session=session)
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("Valid question", auth_session=session, top_k=0)
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("Valid question", auth_session=session, top_k=15)
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("Valid question", auth_session=session, top_k=True)  # type: ignore[arg-type]
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("Valid question", auth_session=session, similarity_threshold=-0.1)
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("Valid question", auth_session=session, similarity_threshold=math.nan)

    def test_rejects_wrong_query_embedding_dimension_and_propagates_embedding_error(self) -> None:
        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_emb.embed_query.return_value = [0.01] * 128

        service = RetrievalService(
            embedding_service=mock_emb,
            repository=MagicMock(),
            auth_validator=_pass_auth,
        )
        with self.assertRaises(RetrievalValidationError):
            service.retrieve("Valid question", auth_session=_make_session())

        mock_emb.embed_query.side_effect = EmbeddingError("Model failed")
        with self.assertRaises(EmbeddingError):
            service.retrieve("Valid question", auth_session=_make_session())

    def test_retrieval_config_from_env(self) -> None:
        with patch.dict(
            os.environ,
            {"RETRIEVAL_TOP_K": "5", "RETRIEVAL_SIMILARITY_THRESHOLD": "0.45"},
            clear=True,
        ):
            cfg = RetrievalConfig.from_env()
        self.assertEqual(cfg.default_top_k, 5)
        self.assertEqual(cfg.default_similarity_threshold, 0.45)

        with patch.dict(os.environ, {"RETRIEVAL_TOP_K": "abc"}, clear=True):
            with self.assertRaises(RetrievalValidationError):
                RetrievalConfig.from_env()

    def test_retrieve_forwards_verify_remote_flag(self) -> None:
        mock_auth = MagicMock()
        mock_auth.validate_session.side_effect = lambda sess, verify_remote=True: sess
        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_emb.embed_query.return_value = [0.05] * 384
        mock_repo = MagicMock()
        mock_repo.search_similar_chunks.return_value = [_chunk("d1", "doc1.pdf", 0, 0.85)]

        service = RetrievalService(
            embedding_service=mock_emb,
            repository=mock_repo,
            auth_service=mock_auth,
        )
        sess = _make_session()
        service.retrieve("q1", auth_session=sess)
        mock_auth.validate_session.assert_called_with(sess, verify_remote=True)

        service.retrieve("q2", auth_session=sess, verify_remote=False)
        mock_auth.validate_session.assert_called_with(sess, verify_remote=False)


if __name__ == "__main__":
    unittest.main()
