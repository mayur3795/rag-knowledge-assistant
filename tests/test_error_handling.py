"""Comprehensive Stage 9.2 positive and negative tests for centralized error handling."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg
import requests
import streamlit as st
from streamlit.testing.v1 import AppTest

from src.config import ConfigurationError, SupabaseAuthConfig, SupabaseConfig
from src.database import get_db_connection
from src.exceptions import (
    AppError,
    CitationValidationError,
    DatabaseConnectionError,
    DatabaseConstraintError,
    DatabaseError,
    DatabaseTimeoutError,
    DocumentError,
    DocumentProcessingError,
    DocumentTooLargeError,
    DuplicateRecordError,
    ExternalServiceError,
    LLMError,
    LLMUnavailableError,
    RecordNotFoundError,
    RetrievalError,
    ValidationError,
    execute_with_retry,
    format_safe_user_error,
)
from src.models.auth import AuthSession, UserProfile
from src.models.retrieval import RetrievalValidationError
from src.repositories.document_repository import DocumentPersistenceError
from src.repositories.retrieval_repository import RetrievalPersistenceError, RetrievalRepository
from src.repositories.supabase_rest import SupabaseRestClient
from src.services.auth_service import (
    AccountDisabledError,
    AuthenticationError,
    AuthorizationError,
    AuthService,
    SessionExpiredError,
)
from src.services.chunking_service import ChunkingError
from src.services.document_extractor import (
    CorruptedPDFError,
    DocumentValidationError,
    FileTooLargeError,
)
from src.services.embedding_service import EmbeddingError
from src.services.ingestion_service import IngestionService
from src.services.llm_service import (
    OllamaConfig,
    OllamaGenerationError,
    OllamaService,
    OllamaTimeoutError,
    OllamaUnavailableError,
)
from src.services.rag_service import RagService

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


def _resp(status_code: int, json_body: object = None, *, content: bytes = b"{}") -> MagicMock:
    r = MagicMock(spec=requests.Response)
    r.status_code = status_code
    r.content = content
    if isinstance(json_body, Exception):
        r.json.side_effect = json_body
    else:
        r.json.return_value = json_body
    return r


def _make_session(uid: str = "11111111-1111-1111-1111-111111111111") -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token="jwt-token",
        refresh_token="ref-token",
        expires_at=int(time.time()) + 3600,
        user_id=uid,
        email="alice@example.com",
        profile=UserProfile(
            id=uid,
            email="alice@example.com",
            full_name="Alice",
            role="user",
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    )


class TestErrorTaxonomyAndHandling(unittest.TestCase):
    """Verify Stage 9.2 error taxonomy, retries, HTTP/DB mapping, Ollama, and UI recovery."""

    def setUp(self) -> None:
        st.cache_resource.clear()
        self.cfg = SupabaseAuthConfig(
            supabase_url="https://testproj.supabase.co",
            anon_key="anon-key",
            timeout_seconds=5.0,
        )

    def test_centralized_error_taxonomy_hierarchy_and_safe_formatting(self) -> None:
        samples: list[tuple[Exception, type]] = [
            (AuthenticationError("bad auth"), AppError),
            (SessionExpiredError("expired"), AppError),
            (AuthorizationError("forbidden"), AppError),
            (AccountDisabledError("disabled"), AppError),
            (ConfigurationError("missing env"), AppError),
            (DatabaseConnectionError("db down"), ExternalServiceError),
            (DocumentValidationError("bad doc"), DocumentError),
            (FileTooLargeError("too big"), DocumentTooLargeError),
            (CorruptedPDFError("bad pdf"), DocumentProcessingError),
            (ChunkingError("bad chunks"), ValidationError),
            (EmbeddingError("emb fail"), AppError),
            (RetrievalValidationError("bad k"), RetrievalError),
            (RetrievalPersistenceError("ret fail"), DatabaseError),
            (DocumentPersistenceError("doc fail"), DatabaseError),
            (OllamaUnavailableError("offline"), LLMUnavailableError),
            (OllamaGenerationError("gen fail"), LLMError),
            (CitationValidationError("bad cite"), ValidationError),
        ]
        for exc, expected_parent in samples:
            self.assertIsInstance(exc, expected_parent)
            self.assertIsInstance(exc, AppError)

        # Safe formatting preserves AppError messages and hides raw internal Exceptions
        self.assertEqual(
            format_safe_user_error(OllamaTimeoutError("Timed out"), default_message="Generic"),
            "Timed out",
        )
        self.assertEqual(
            format_safe_user_error(RuntimeError("internal secret traceback"), default_message="Generic error"),
            "Generic error",
        )

    def test_bounded_retry_only_on_idempotent_transient_errors(self) -> None:
        calls = 0

        def _flaky_read() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise requests.Timeout("transient timeout")
            return "ok"

        with patch("src.exceptions.time.sleep"):
            self.assertEqual(execute_with_retry("read_op", _flaky_read, idempotent=True), "ok")
        self.assertEqual(calls, 2)

        # Non-idempotent write must NEVER retry
        write_calls = 0

        def _flaky_write() -> str:
            nonlocal write_calls
            write_calls += 1
            raise requests.Timeout("write timeout")

        with self.assertRaises(requests.Timeout):
            execute_with_retry("write_op", _flaky_write, idempotent=False)
        self.assertEqual(write_calls, 1)

    def test_supabase_rest_error_mapping_and_malformed_json(self) -> None:
        session = MagicMock(spec=requests.Session)
        client = SupabaseRestClient(self.cfg, http_session=session)

        # Non-retryable RPC constraint / duplicate / not-found / timeout mappings
        session.post.return_value = _resp(409, {"code": "23505", "message": "duplicate key"})
        with self.assertRaises(DuplicateRecordError):
            client.rpc("jwt", "ingest_document_with_chunks", {})
        self.assertEqual(session.post.call_count, 1)

        session.post.return_value = _resp(400, {"code": "22023", "message": "bad chunk_index"})
        with self.assertRaises(DatabaseConstraintError):
            client.rpc("jwt", "ingest_document_with_chunks", {})

        session.post.return_value = _resp(404, {"code": "PGRST116", "message": "not found"})
        with self.assertRaises(RecordNotFoundError):
            client.rpc("jwt", "match_document_chunks", {}, idempotent=True)

        # Idempotent GET retries transient 503 and recovers cleanly
        session.request.side_effect = [
            _resp(503, {"message": "overloaded"}),
            _resp(200, [{"id": "doc-1"}]),
        ]
        with patch("src.exceptions.time.sleep"):
            res = client.request("jwt", "GET", "documents")
        self.assertEqual(res, [{"id": "doc-1"}])
        self.assertEqual(session.request.call_count, 2)

        # Persistent 504 on idempotent read -> DatabaseTimeoutError after bounded attempts
        session.request.side_effect = [
            _resp(504, {"message": "gateway timeout"}),
            _resp(504, {"message": "gateway timeout"}),
        ]
        with patch("src.exceptions.time.sleep"):
            with self.assertRaises(DatabaseTimeoutError):
                client.request("jwt", "GET", "documents")

        # Malformed JSON body -> DatabaseError (no raw JSONDecodeError)
        session.request.side_effect = None
        session.request.return_value = _resp(200, ValueError("bad json"), content=b"not-json")
        with self.assertRaises(DatabaseError):
            client.request("jwt", "GET", "documents")

    def test_database_connect_timeout_mapped_to_database_timeout_error(self) -> None:
        cfg = SupabaseConfig(
            host="db.test.supabase.co",
            port=5432,
            dbname="postgres",
            user="postgres",
            password="pw",
            sslmode="require",
        )
        with patch(
            "src.database.psycopg.connect",
            side_effect=psycopg.OperationalError("connection timed out"),
        ):
            with self.assertRaises(DatabaseTimeoutError):
                get_db_connection(cfg, connect_timeout=2)

    def test_auth_service_malformed_json_and_idempotent_validation_retry(self) -> None:
        session_http = MagicMock(spec=requests.Session)
        auth = AuthService(self.cfg, http_session=session_http)

        # Malformed JSON on sign_in -> safe AuthenticationError
        session_http.post.return_value = _resp(200, ValueError("bad json"))
        with self.assertRaises(AuthenticationError):
            auth.sign_in("alice@example.com", "strongpass")

        # validate_session retries idempotent GET once after transient timeout
        sess = _make_session()
        session_http.get.side_effect = [
            requests.Timeout("blip"),
            _resp(200, {"id": sess.user_id, "email": "alice@example.com"}),
            _resp(
                200,
                [
                    {
                        "id": sess.user_id,
                        "email": "alice@example.com",
                        "full_name": "Alice",
                        "role": "user",
                        "is_active": True,
                        "created_at": datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).isoformat(),
                        "updated_at": datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).isoformat(),
                    }
                ],
            ),
        ]
        with patch("src.exceptions.time.sleep"):
            validated = auth.validate_session(sess, verify_remote=True)
        self.assertEqual(validated.user_id, sess.user_id)

    def test_ollama_oom_malformed_payload_and_list_models_retry(self) -> None:
        session = MagicMock(spec=requests.Session)
        svc = OllamaService(OllamaConfig(model_name="qwen2.5:1.5b"), http_session=session)

        # Health check list_models retries once on transient ConnectionError
        session.get.side_effect = [
            requests.ConnectionError("temporary reset"),
            _resp(200, {"models": [{"name": "qwen2.5:1.5b"}]}),
        ]
        with patch("src.exceptions.time.sleep"):
            health = svc.check_health()
        self.assertTrue(health.available)
        self.assertTrue(health.model_installed)

        # HTTP 500 OOM payload -> descriptive OllamaGenerationError (no retry on POST)
        session.post.return_value = _resp(500, {"error": "unable to allocate memory buffer"})
        with self.assertRaises(OllamaGenerationError) as ctx:
            svc.generate_chat("sys", "user")
        self.assertIn("memory", str(ctx.exception).lower())
        self.assertEqual(session.post.call_count, 1)

        # HTTP 200 payload containing upstream error field -> OllamaGenerationError
        session.post.return_value = _resp(200, {"error": "model runner stopped"})
        with self.assertRaises(OllamaGenerationError):
            svc.generate_chat("sys", "user")

    def test_retrieval_and_rag_unexpected_errors_and_ingestion_failures(self) -> None:
        sess = _make_session()
        # Retrieval timeout propagated cleanly from repository
        mock_rest = MagicMock()
        mock_rest.rpc.side_effect = DatabaseTimeoutError("timed out")
        ret_repo = RetrievalRepository(rest_client=mock_rest)
        with self.assertRaises(DatabaseTimeoutError):
            ret_repo.search_similar_chunks(sess, [0.01] * 384)

        # RAG catches unexpected RuntimeError in retrieval without crashing or exposing secrets
        mock_ret_svc = MagicMock()
        mock_ret_svc.retrieve.side_effect = RuntimeError("raw internal bug secret-xyz")
        rag = RagService(
            retrieval_service=mock_ret_svc,
            llm_service=MagicMock(config=OllamaConfig()),
            auth_validator=lambda s: s,  # type: ignore[arg-type]
        )
        res = rag.answer_question("What is inside?", auth_session=sess)
        self.assertEqual(res.status, "error")
        self.assertEqual(res.citations, [])
        self.assertNotIn("secret-xyz", res.answer)
        self.assertNotIn("secret-xyz", res.error_message or "")

        # Ingestion embedding failure returns failed IngestionResult and avoids DB writes
        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_emb.embed_texts.side_effect = EmbeddingError("Embedding model unavailable")
        mock_doc_repo = MagicMock()
        mock_doc_repo.find_completed_document.return_value = None
        ing = IngestionService(
            embedding_service=mock_emb,
            repository=mock_doc_repo,
            auth_validator=lambda s: s,  # type: ignore[arg-type]
        )
        ing_res = ing.ingest_document("sample.txt", b"Valid text content for testing.", auth_session=sess)
        self.assertEqual(ing_res.status, "failed")
        self.assertIsNone(ing_res.document_id)
        mock_doc_repo.save_document_with_chunks.assert_not_called()

    def test_ui_chat_clears_session_when_account_disabled_mid_session(self) -> None:
        sess = _make_session()
        mock_auth = MagicMock()
        mock_auth.validate_session.return_value = sess
        mock_auth.admin_list_users.return_value = []

        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []

        mock_rag = MagicMock()
        mock_rag.llm_service.config.model_name = "qwen2.5:1.5b"
        mock_rag.retrieval_service.config.default_top_k = 3
        mock_rag.retrieval_service.config.default_similarity_threshold = 0.35
        mock_rag.answer_question.return_value = MagicMock(
            query="hello",
            answer="Your account has been disabled. Please contact an administrator.",
            citations=[],
            has_sufficient_context=False,
            model_name="qwen2.5:1.5b",
            retrieval_count=0,
            status="error",
            retrieval_latency_ms=0.0,
            llm_latency_ms=0.0,
            total_latency_ms=1.0,
            error_message="Your account has been disabled.",
        )

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=mock_rag),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = sess
            at.session_state["auth_session_validated_at"] = time.monotonic()
            at.session_state["cached_documents"] = ["stale"]
            at.run(timeout=15)
            at.chat_input[0].set_value("Question while disabled").run(timeout=15)

        self.assertFalse(at.exception)
        self.assertNotIn("auth_session", at.session_state)
        self.assertNotIn("cached_documents", at.session_state)
        self.assertEqual(len(at.chat_input), 0)


if __name__ == "__main__":
    unittest.main()
