"""UI tests for Streamlit Authentication, Session Isolation, Document Management, and RAG Chat."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import streamlit as st
from streamlit.testing.v1 import AppTest

from src.database import DatabaseConnectionError
from src.models.auth import AuthSession, UserProfile
from src.models.document import DocumentRecord
from src.models.rag import RagResponse, SourceCitation

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


def _make_session(user_id: str, email: str, *, role: str = "user") -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token=f"jwt-{user_id}",
        refresh_token=f"ref-{user_id}",
        expires_at=int(time.time()) + 3600,
        user_id=user_id,
        email=email,
        profile=UserProfile(
            id=user_id,
            email=email,
            full_name=email.split("@")[0].title(),
            role=role,  # type: ignore[arg-type]
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    )


def _mock_auth_service(session_to_return: AuthSession | None = None) -> MagicMock:
    auth = MagicMock()
    auth.validate_session.side_effect = lambda sess, verify_remote=False: sess
    if session_to_return is not None:
        auth.sign_in.return_value = session_to_return
    auth.admin_list_users.return_value = []
    return auth


def _mock_rag_service() -> MagicMock:
    rag = MagicMock()
    rag.llm_service.config.model_name = "qwen2.5:1.5b"
    rag.retrieval_service.config.default_top_k = 3
    rag.retrieval_service.config.default_similarity_threshold = 0.35
    return rag


class TestStreamlitAppUI(unittest.TestCase):
    """Verify `app.py` auth gate, cross-user isolation, upload/list, and RAG chat UI."""

    def setUp(self) -> None:
        st.cache_resource.clear()

    def test_unauthenticated_user_cannot_access_dashboard_or_chat(self) -> None:
        mock_auth = _mock_auth_service()
        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
        ):
            at = AppTest.from_file(APP_PATH).run(timeout=15)

        self.assertFalse(at.exception)
        self.assertEqual([t.value for t in at.title], ["Mini Knowledge AI – RAG Assistant"])
        self.assertEqual(len(at.chat_input), 0)
        self.assertEqual(len(at.dataframe), 0)
        self.assertGreaterEqual(len(at.text_input), 2)

    def test_authenticated_user_renders_documents_and_no_admin_tab(self) -> None:
        session_a = _make_session("user-a", "alice@example.com", role="user")
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = [
            DocumentRecord(
                id="33333333-3333-3333-3333-333333333333",
                file_name="sample.pdf",
                file_type="pdf",
                file_size=2048,
                status="completed",
                created_at=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
                chunk_count=4,
            )
        ]

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.run(timeout=15)

        self.assertFalse(at.exception, msg=f"Unexpected exception: {at.exception}")
        self.assertEqual(len(at.dataframe), 1)
        self.assertEqual(len(at.chat_input), 1)
        mock_auth.admin_list_users.assert_not_called()

    def test_app_handles_empty_documents_and_db_unavailable_gracefully(self) -> None:
        session_a = _make_session("user-a", "alice@example.com")
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.run(timeout=15)

        self.assertFalse(at.exception)
        self.assertTrue(any("not uploaded any documents yet" in m.value for m in at.info))

        # Database unavailable
        st.cache_resource.clear()
        mock_ingestion.list_user_documents.side_effect = DatabaseConnectionError("DB down")
        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at2 = AppTest.from_file(APP_PATH)
            at2.session_state["auth_session"] = session_a
            at2.run(timeout=15)

        self.assertFalse(at2.exception)
        self.assertTrue(any("Unable to load ingested documents" in w.value for w in at2.warning))

    def test_chat_submission_and_cross_user_cache_isolation(self) -> None:
        session_a = _make_session("user-a", "alice@example.com")
        session_b = _make_session("user-b", "bob@example.com")
        mock_auth = _mock_auth_service()

        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        doc_a = DocumentRecord(
            id="doc-a",
            file_name="alice_manual.pdf",
            file_type="pdf",
            file_size=1024,
            status="completed",
            created_at=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            chunk_count=2,
        )
        mock_ingestion.list_user_documents.side_effect = lambda sess, limit=50, verify_remote=True: (
            [doc_a] if sess.user_id == "user-a" else []
        )

        mock_rag = _mock_rag_service()
        mock_rag.answer_question.return_value = RagResponse(
            query="What are the remote work and meal reimbursement policies?",
            answer="Employees may work remotely up to **3 days per week** [S1].",
            citations=[],
            has_sufficient_context=True,
            model_name="qwen2.5:1.5b",
            retrieval_count=1,
            status="success",
            retrieval_latency_ms=42.0,
            llm_latency_ms=120.0,
            total_latency_ms=162.0,
        )
        mock_rag.answer_question.return_value = RagResponse(
            query="How are embeddings stored?",
            answer="Embeddings are stored in Supabase pgvector [S1].",
            citations=[
                SourceCitation(
                    citation_id="S1",
                    document_id="doc-a",
                    file_name="alice_manual.pdf",
                    chunk_index=0,
                    page_number=1,
                    page_numbers=[1],
                    similarity=0.88,
                    excerpt="Embeddings are stored in Supabase pgvector.",
                )
            ],
            has_sufficient_context=True,
            model_name="qwen2.5:1.5b",
            retrieval_count=1,
            status="success",
            retrieval_latency_ms=45.0,
            llm_latency_ms=210.0,
            total_latency_ms=260.0,
        )

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=mock_rag),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.run(timeout=15)
            at.chat_input[0].set_value("How are embeddings stored?").run(timeout=15)

            chat_texts = [m.markdown[0].value for m in at.chat_message]
            self.assertIn("Embeddings are stored in Supabase pgvector [S1].", chat_texts)

            # Switch user in same browser session -> User A's chat & docs cache must be wiped!
            at.session_state["auth_session"] = session_b
            at.run(timeout=15)

        self.assertEqual(len(at.chat_message), 0)
        self.assertEqual(len(at.dataframe), 0)

    def test_admin_user_sees_admin_panel(self) -> None:
        admin_session = _make_session("admin-1", "admin@example.com", role="admin")
        user_a = _make_session("user-a", "alice@example.com", role="user").profile
        mock_auth = _mock_auth_service()
        mock_auth.admin_list_users.return_value = [admin_session.profile, user_a]

        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = admin_session
            at.run(timeout=15)

        self.assertFalse(at.exception)
        mock_auth.admin_list_users.assert_called_once()
        self.assertEqual(len(at.dataframe), 1)

    def test_ttl_triggers_remote_revalidation_and_clears_disabled_user_cache(self) -> None:
        from src.services.auth_service import AccountDisabledError

        session_a = _make_session("user-a", "alice@example.com")
        mock_auth = _mock_auth_service()
        mock_auth.validate_session.side_effect = AccountDisabledError(
            "Your account has been disabled. Please contact an administrator."
        )

        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.session_state["auth_session_validated_at"] = 0.0
            at.session_state["cached_documents"] = ["stale-doc"]
            at.session_state["chat_messages"] = [{"role": "user", "content": "private"}]
            at.run(timeout=15)

        self.assertFalse(at.exception)
        mock_auth.validate_session.assert_called_once_with(session_a, verify_remote=True)
        self.assertNotIn("auth_session", at.session_state)
        self.assertNotIn("cached_documents", at.session_state)
        self.assertNotIn("chat_messages", at.session_state)
        self.assertEqual(len(at.chat_input), 0)

    def test_unexpected_internal_errors_are_sanitized_in_ui(self) -> None:
        session_a = _make_session("user-a", "alice@example.com")
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.side_effect = RuntimeError("internal-secret-stack-token")

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.run(timeout=15)

        self.assertFalse(at.exception)
        warnings = "\n".join(w.value for w in at.warning)
        self.assertIn("unexpected internal error", warnings.lower())
        self.assertNotIn("internal-secret-stack-token", warnings)

    def test_delete_document_clears_upload_signature_and_shows_notice(self) -> None:
        session_a = _make_session("user-a", "alice@example.com")
        mock_auth = _mock_auth_service()
        doc_id = "44444444-4444-4444-4444-444444444444"
        doc_a = DocumentRecord(
            id=doc_id,
            file_name="policy.pdf",
            file_type="pdf",
            file_size=1024,
            status="completed",
            created_at=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
            chunk_count=2,
        )
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.side_effect = [[doc_a], []]
        mock_ingestion.delete_user_document.return_value = True

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.session_state["last_upload_signature"] = "user-a:policy.pdf:1024:abc"
            at.session_state["last_ingestion_result"] = MagicMock(document_id=doc_id, status="completed")
            at.run(timeout=15)
            del_btn = next(b for b in at.button if b.key == "delete_doc_btn")
            del_btn.click().run(timeout=15)

        self.assertFalse(at.exception)
        mock_ingestion.delete_user_document.assert_called_once_with(session_a, doc_id, verify_remote=False)
        self.assertNotIn("last_upload_signature", at.session_state)
        self.assertNotIn("last_ingestion_result", at.session_state)
        self.assertTrue(any("Document deleted." in s.value for s in at.success))

    def test_ttl_reused_within_window_and_invalidated_on_token_change(self) -> None:
        import hashlib

        session_a = _make_session("user-a", "alice@example.com")
        refreshed_a = AuthSession(
            access_token="jwt-user-a-refreshed",
            refresh_token="ref-user-a-2",
            expires_at=int(time.time()) + 3600,
            user_id="user-a",
            email="alice@example.com",
            profile=session_a.profile,
        )
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []
        mock_rag = _mock_rag_service()
        mock_rag.answer_question.return_value = RagResponse(
            query="What are the remote work and meal reimbursement policies?",
            answer="Employees may work remotely up to **3 days per week** [S1].",
            citations=[],
            has_sufficient_context=True,
            model_name="qwen2.5:1.5b",
            retrieval_count=1,
            status="success",
            retrieval_latency_ms=42.0,
            llm_latency_ms=120.0,
            total_latency_ms=162.0,
        )
        mock_rag.answer_question.return_value = RagResponse(
            query="Ping?",
            answer="Pong.",
            citations=[],
            has_sufficient_context=False,
            model_name="qwen2.5:1.5b",
            retrieval_count=0,
            status="no_context",
            retrieval_latency_ms=250.0,
            llm_latency_ms=0.0,
            total_latency_ms=251.0,
        )

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=mock_rag),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.session_state["session_owner_user_id"] = "user-a"
            at.session_state["auth_session_validated_at"] = time.monotonic()
            at.session_state["auth_session_token_fp"] = hashlib.sha256(
                session_a.access_token.encode("utf-8")
            ).hexdigest()[:16]
            at.run(timeout=15)

            # Within 60s TTL & matching token fingerprint -> NO remote verify
            mock_auth.validate_session.assert_called_with(session_a, verify_remote=False)
            at.chat_input[0].set_value("Ping?").run(timeout=15)
            mock_rag.answer_question.assert_called_with("Ping?", auth_session=session_a, verify_remote=False)

            # Token refreshed/changed -> MUST immediately re-verify remotely
            at.session_state["auth_session"] = refreshed_a
            at.run(timeout=15)
            mock_auth.validate_session.assert_called_with(refreshed_a, verify_remote=True)

    def test_disabled_user_rpc_error_in_chat_clears_session(self) -> None:
        session_a = _make_session("user-a", "alice@example.com")
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []
        mock_rag = _mock_rag_service()
        mock_rag.answer_question.return_value = RagResponse(
            query="What are the remote work and meal reimbursement policies?",
            answer="Employees may work remotely up to **3 days per week** [S1].",
            citations=[],
            has_sufficient_context=True,
            model_name="qwen2.5:1.5b",
            retrieval_count=1,
            status="success",
            retrieval_latency_ms=42.0,
            llm_latency_ms=120.0,
            total_latency_ms=162.0,
        )
        mock_rag.answer_question.return_value = RagResponse(
            query="Secret?",
            answer="Unable to retrieve relevant documents right now. Please try again shortly.",
            citations=[],
            has_sufficient_context=False,
            model_name="qwen2.5:1.5b",
            retrieval_count=0,
            status="error",
            error_message="Unauthorized: active authenticated user required.",
        )

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=mock_rag),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.run(timeout=15)
            at.chat_input[0].set_value("Secret?").run(timeout=15)

        self.assertFalse(at.exception)
        self.assertNotIn("auth_session", at.session_state)
        self.assertNotIn("auth_session_token_fp", at.session_state)
        self.assertNotIn("auth_session_validated_at", at.session_state)

    def test_opaque_session_store_lifecycle_and_expiration(self) -> None:
        from app import _OpaqueSessionStore

        session_a = _make_session("user-a", "alice@example.com")
        session_b = _make_session("user-b", "bob@example.com")
        session_c = _make_session("user-c", "carol@example.com")

        # Bounded LRU + creation/retrieval/deletion
        store = _OpaqueSessionStore(max_entries=2, ttl_seconds=60)
        sid_a = store.create(session_a)
        sid_b = store.create(session_b)
        self.assertEqual(store.get(sid_a), session_a)
        sid_c = store.create(session_c)  # evicts sid_b (LRU)
        self.assertIsNone(store.get(sid_b))
        self.assertEqual(store.get(sid_a), session_a)
        self.assertEqual(store.get(sid_c), session_c)

        store.delete(sid_a)
        self.assertIsNone(store.get(sid_a))
        self.assertIsNone(store.get(None))
        self.assertIsNone(store.get(""))

        # Expired TTL entry must return None and be removed
        short_store = _OpaqueSessionStore(max_entries=4, ttl_seconds=0)
        expired_sid = short_store.create(session_a)
        self.assertIsNone(short_store.get(expired_sid))

        # AppTest verifies Sign In queues cookie persistence safely without leaking raw JWT
        mock_auth = _mock_auth_service(session_to_return=session_a)
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []
        mock_cc = MagicMock()
        mock_cc.get.return_value = None
        with (
            patch("streamlit_cookies_controller.CookieController", return_value=mock_cc),
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH).run(timeout=15)
            at.text_input(key="signin_email").set_value("alice@example.com")
            at.text_input(key="signin_password").set_value("strongpass123")
            next(b for b in at.button if b.label == "Sign In").click().run(timeout=15)

        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["auth_session"].user_id, "user-a")
        self.assertIn("opaque_session_id", at.session_state)
        mock_cc.set.assert_called_once()
        set_args, set_kwargs = mock_cc.set.call_args
        self.assertEqual(set_args[0], "mka_rag_sid_7f3c")
        self.assertEqual(set_args[1], at.session_state["opaque_session_id"])
        self.assertNotEqual(set_args[1], session_a.access_token)
        self.assertNotEqual(set_args[1], session_a.refresh_token)
        self.assertEqual(set_kwargs["same_site"], "lax")
        self.assertEqual(set_kwargs["path"], "/")

    def test_multiple_file_upload_batch_summary_and_delete_cleanup(self) -> None:
        from src.models.document import IngestionResult

        session_a = _make_session("user-a", "alice@example.com")
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = []
        r1 = IngestionResult(
            document_id="doc-1",
            file_name="a.txt",
            file_type="txt",
            file_size=10,
            page_count=1,
            chunk_count=1,
            embedding_dimension=384,
            status="completed",
            duration_seconds=0.1,
        )
        r2 = IngestionResult(
            document_id="doc-2",
            file_name="b.pdf",
            file_type="pdf",
            file_size=20,
            page_count=2,
            chunk_count=3,
            embedding_dimension=384,
            status="completed",
            duration_seconds=0.2,
            is_duplicate=True,
        )

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.session_state["session_owner_user_id"] = "user-a"
            at.session_state["last_batch_results"] = [r1, r2]
            at.run(timeout=15)

        self.assertFalse(at.exception)
        self.assertTrue(any("Batch Upload Summary" in s.value for s in at.subheader))
        metric_map = {m.label: m.value for m in at.metric}
        self.assertEqual(metric_map["Ingested"], "1")
        self.assertEqual(metric_map["Duplicates Skipped"], "1")
        self.assertEqual(metric_map["Failed"], "0")

    def test_user_chat_history_store_new_chat_switching_and_isolation(self) -> None:
        from app import _UserChatHistoryStore

        store = _UserChatHistoryStore(max_users=2, max_threads_per_user=2, max_messages_per_thread=10)
        t1 = store.create_thread("user-a")
        store.save_messages(
            "user-a",
            t1,
            [
                {"role": "user", "content": "What is the remote work policy after onboarding?"},
                {"role": "assistant", "content": "Up to 3 days per week [S1]."},
            ],
        )
        # Auto-titled from first user question
        threads_a = store.list_threads("user-a")
        self.assertEqual(len(threads_a), 1)
        self.assertTrue(threads_a[0]["title"].startswith("What is the remote work policy"))

        # New chat preserves previous thread in history
        t2 = store.create_thread("user-a")
        store.save_messages("user-a", t2, [{"role": "user", "content": "Second chat question"}])
        self.assertEqual([t["id"] for t in store.list_threads("user-a")], [t2, t1])
        self.assertEqual(len(store.get_messages("user-a", t1) or []), 2)

        # User B can NEVER read or delete User A's threads
        self.assertEqual(store.list_threads("user-b"), [])
        self.assertIsNone(store.get_messages("user-b", t1))
        store.delete_thread("user-b", t1)
        self.assertIsNotNone(store.get_messages("user-a", t1))

        # LRU cap evicts oldest thread when exceeding max_threads_per_user=2
        t3 = store.create_thread("user-a")
        self.assertEqual(len(store.list_threads("user-a")), 2)
        self.assertIsNone(store.get_messages("user-a", t1))
        self.assertIsNotNone(store.get_messages("user-a", t2))
        self.assertIsNotNone(store.get_messages("user-a", t3))

        # Delete active thread & clear thread
        store.clear_thread("user-a", t2)
        self.assertEqual(store.get_messages("user-a", t2), [])
        store.delete_thread("user-a", t3)
        self.assertIsNone(store.get_messages("user-a", t3))

    def test_source_viewer_url_and_authenticated_highlighted_view(self) -> None:
        from app import _build_source_viewer_url

        doc_id = "77777777-7777-7777-7777-777777777777"
        url = _build_source_viewer_url(doc_id, 1, 2)
        self.assertEqual(url, f"?doc={doc_id}&chunk=1&page=2")
        self.assertIsNone(_build_source_viewer_url(None, 0, 1))

        session_a = _make_session("user-a", "alice@example.com")
        doc_a = DocumentRecord(
            id=doc_id,
            file_name="company_policy.pdf",
            file_type="pdf",
            file_size=2048,
            status="completed",
            created_at=datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc),
            chunk_count=2,
        )
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = [doc_a]
        mock_ingestion.get_user_document.return_value = doc_a
        mock_ingestion.get_user_document_chunks.return_value = [
            {"chunk_index": 0, "content": "Line one\nLine two", "page_number": 1, "metadata": {"page_numbers": [1]}},
            {"chunk_index": 1, "content": "PTO is <script>alert(1)</script> 20 days", "page_number": 2, "metadata": {"page_numbers": [2]}},
        ]

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=_mock_rag_service()),
            patch("streamlit.components.v1.html") as mock_html,
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.query_params["doc"] = doc_id
            at.query_params["chunk"] = "1"
            at.query_params["page"] = "2"
            at.run(timeout=15)

        self.assertFalse(at.exception)
        self.assertTrue(any("Source Document: company_policy.pdf" in s.value for s in at.subheader))
        rendered_md = "\n".join(m.value for m in at.markdown)
        self.assertIn("mka-target-chunk", rendered_md)
        self.assertIn("CITED SOURCE", rendered_md)
        self.assertIn("L3", rendered_md)
        self.assertNotIn("<script>alert(1)</script>", rendered_md)
        self.assertTrue(mock_html.called)
        self.assertIn("scrollIntoView", str(mock_html.call_args.args[0]))

    def test_cross_tab_logout_token_sync_and_network_error_preservation(self) -> None:
        from unittest.mock import MagicMock, patch
        import app as app_mod
        from src.services.auth_service import AuthenticationError, SessionExpiredError

        session_v1 = _make_session("user-a", "alice@example.com")
        session_v2 = AuthSession(
            access_token="jwt-user-a-rotated-v2",
            refresh_token="ref-user-a-rotated-v2",
            expires_at=int(time.time()) + 3600,
            user_id="user-a",
            email="alice@example.com",
            profile=session_v1.profile,
        )
        store = app_mod.get_opaque_session_store()
        sid = store.create(session_v1)

        # 1. Cross-tab token rotation sync: Tab 2 adopts v2 rotated by Tab 1
        fake_state: dict = {"auth_session": session_v1, "opaque_session_id": sid}
        store.put(sid, session_v2)
        mock_auth = _mock_auth_service()
        with (
            patch.object(app_mod.st, "session_state", fake_state),
            patch.object(app_mod.st, "warning"),
        ):
            active, evt = app_mod._reconcile_auth_session(mock_auth, None)
        self.assertIsNotNone(active)
        self.assertEqual(active.access_token, "jwt-user-a-rotated-v2")
        self.assertEqual(evt, "TOKEN_REFRESHED")

        # 2. Transient network failure (retryable=True) MUST preserve session (no auto-logout!)
        mock_auth.validate_session.side_effect = AuthenticationError(
            "Unable to validate authentication token (ConnectionError).",
            retryable=True,
        )
        fake_state["auth_session_validated_at"] = 0.0
        with (
            patch.object(app_mod.st, "session_state", fake_state),
            patch.object(app_mod.st, "warning") as mock_warn,
        ):
            active_net, evt_net = app_mod._reconcile_auth_session(mock_auth, None)
        self.assertIsNotNone(active_net)
        self.assertEqual(evt_net, "NETWORK_ERROR")
        self.assertIn("auth_session", fake_state)
        self.assertTrue(mock_warn.called)

        # 3. Genuine expired/revoked refresh token clears session cleanly
        mock_auth.validate_session.side_effect = SessionExpiredError("Refresh token revoked.")
        with (
            patch.object(app_mod.st, "session_state", fake_state),
            patch.object(app_mod.st, "warning"),
        ):
            active_exp, evt_exp = app_mod._reconcile_auth_session(mock_auth, None)
        self.assertIsNone(active_exp)
        self.assertEqual(evt_exp, "SESSION_INVALID")
        self.assertNotIn("auth_session", fake_state)

        # 4. Cross-tab sign-out sync: Tab 1 deletes sid -> Tab 2 immediately logs out
        sid2 = store.create(session_v1)
        tab2_state: dict = {"auth_session": session_v1, "opaque_session_id": sid2}
        store.delete(sid2)  # Tab 1 signed out
        with (
            patch.object(app_mod.st, "session_state", tab2_state),
            patch.object(app_mod.st, "warning"),
        ):
            active_tab2, evt_tab2 = app_mod._reconcile_auth_session(_mock_auth_service(), None)
        self.assertIsNone(active_tab2)
        self.assertEqual(evt_tab2, "SIGNED_OUT")
        self.assertNotIn("auth_session", tab2_state)

        # 5. Per-handle refresh locks are distinct per session and cleaned up on delete
        sid3 = store.create(session_v1)
        lock_a = store.get_refresh_lock(sid3)
        self.assertIs(lock_a, store.get_refresh_lock(sid3))
        store.delete(sid3)
        self.assertIsNot(lock_a, store.get_refresh_lock(sid3))
        store.delete(sid3)

    def test_quick_prompt_on_click_queues_and_executes_cleanly(self) -> None:
        session_a = _make_session("user-a", "alice@example.com")
        doc_a = DocumentRecord(
            id="88888888-8888-8888-8888-888888888888",
            file_name="company_policy.pdf",
            file_type="pdf",
            file_size=1024,
            status="completed",
            created_at=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
            chunk_count=2,
        )
        mock_auth = _mock_auth_service()
        mock_ingestion = MagicMock()
        mock_ingestion.max_file_size_bytes = 10 * 1024 * 1024
        mock_ingestion.list_user_documents.return_value = [doc_a]
        mock_rag = _mock_rag_service()
        mock_rag.answer_question.return_value = RagResponse(
            query="What are the remote work and meal reimbursement policies?",
            answer="Employees may work remotely up to **3 days per week** [S1].",
            citations=[],
            has_sufficient_context=True,
            model_name="qwen2.5:1.5b",
            retrieval_count=1,
            status="success",
            retrieval_latency_ms=42.0,
            llm_latency_ms=120.0,
            total_latency_ms=162.0,
        )

        with (
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
            patch("src.services.ingestion_service.IngestionService", return_value=mock_ingestion),
            patch("src.services.rag_service.RagService", return_value=mock_rag),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = session_a
            at.session_state["session_owner_user_id"] = "user-a"
            at.run(timeout=20)
            at.button(key="quick_prompt_0").click().run(timeout=20)

        self.assertFalse(at.exception)
        self.assertEqual(mock_rag.answer_question.call_count, 1)
        called_prompt = mock_rag.answer_question.call_args.args[0]
        self.assertIn("remote work", called_prompt.lower())
        self.assertIsNone(at.session_state.get("pending_quick_prompt"))
        self.assertEqual(len(at.session_state["chat_messages"]), 2)
        self.assertFalse(any(b.key and b.key.startswith("quick_prompt_") for b in at.button))


if __name__ == "__main__":
    unittest.main()
