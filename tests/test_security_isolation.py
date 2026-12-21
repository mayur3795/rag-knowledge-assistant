"""Cross-user security, isolation, and negative authorization tests."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock

from src.models.auth import AuthSession, UserProfile
from src.models.retrieval import RetrievalValidationError
from src.repositories.document_repository import DocumentPersistenceError, DocumentRepository
from src.repositories.retrieval_repository import RetrievalRepository
from src.services.auth_service import (
    AccountDisabledError,
    AuthenticationError,
    AuthorizationError,
)
from src.services.ingestion_service import IngestionService
from src.services.llm_service import OllamaConfig
from src.services.rag_service import INSUFFICIENT_CONTEXT_ANSWER, RagService
from src.services.retrieval_service import RetrievalService


def _user_session(user_id: str, email: str, token: str, *, active: bool = True, role: str = "user") -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token=token,
        refresh_token=f"ref-{user_id}",
        expires_at=int(time.time()) + 3600,
        user_id=user_id,
        email=email,
        profile=UserProfile(
            id=user_id,
            email=email,
            full_name=email.split("@")[0],
            role=role,  # type: ignore[arg-type]
            is_active=active,
            created_at=now,
            updated_at=now,
        ),
    )


class _InMemoryRlsSimulator:
    """Simulates PostgreSQL RLS ownership enforcement across User A and User B tokens."""

    def __init__(self, token_to_uid: dict[str, str], disabled_uids: set[str] | None = None) -> None:
        self.token_to_uid = token_to_uid
        self.disabled_uids = disabled_uids or set()
        self.docs: dict[str, dict[str, Any]] = {}
        self.chunks: list[dict[str, Any]] = []
        self._counter = 0

    def _uid(self, token: str) -> str:
        uid = self.token_to_uid.get(token)
        if not uid:
            raise AuthenticationError("Invalid token.")
        if uid in self.disabled_uids:
            raise AccountDisabledError("Account disabled.")
        return uid

    def rpc(self, token: str, fn: str, payload: dict[str, Any]) -> Any:
        uid = self._uid(token)
        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).isoformat()
        if fn == "ingest_document_with_chunks":
            self._counter += 1
            doc_id = f"00000000-0000-0000-0000-{self._counter:012d}"
            self.docs[doc_id] = {
                "id": doc_id,
                "user_id": uid,
                "file_name": payload["p_file_name"],
                "file_type": payload["p_file_type"],
                "file_size": payload["p_file_size"],
                "status": "completed",
                "created_at": now,
                "chunk_count": len(payload["p_chunks"]),
            }
            for ch in payload["p_chunks"]:
                self.chunks.append({"document_id": doc_id, "user_id": uid, **ch})
            return [self.docs[doc_id]]

        if fn == "list_user_documents":
            return [d for d in self.docs.values() if d["user_id"] == uid]

        if fn == "match_document_chunks":
            filter_id = payload.get("filter_document_id")
            results = []
            for ch in self.chunks:
                if ch["user_id"] != uid:
                    continue
                if filter_id and ch["document_id"] != filter_id:
                    continue
                doc = self.docs[ch["document_id"]]
                results.append(
                    {
                        "document_id": ch["document_id"],
                        "file_name": doc["file_name"],
                        "chunk_index": ch["chunk_index"],
                        "content": ch["content"],
                        "page_number": ch["page_number"],
                        "metadata": ch["metadata"],
                        "cosine_distance": 0.12,
                    }
                )
            return results[: payload["match_count"]]

        raise AuthorizationError("Unauthorized RPC")

    def request(self, token: str, method: str, path: str, *, params: dict | None = None, **_kwargs) -> Any:
        uid = self._uid(token)
        p = params or {}
        if method == "GET" and "file_name" in p and "file_size" in p:
            target_name = p["file_name"].removeprefix("eq.")
            target_size = int(p["file_size"].removeprefix("eq."))
            target_status = p.get("status", "eq.completed").removeprefix("eq.")
            matches = [
                d
                for d in self.docs.values()
                if d["user_id"] == uid
                and d["file_name"] == target_name
                and d["file_size"] == target_size
                and d["status"] == target_status
            ]
            matches.sort(key=lambda d: d["created_at"], reverse=True)
            return matches[:1]
        doc_id = p.get("id", "").removeprefix("eq.")
        doc = self.docs.get(doc_id)
        if method == "GET":
            return [doc] if doc and doc["user_id"] == uid else []
        if method == "DELETE":
            if doc and doc["user_id"] == uid:
                del self.docs[doc_id]
                self.chunks = [c for c in self.chunks if c["document_id"] != doc_id]
                return [{"id": doc_id}]
            return []
        return []


class TestMultiUserSecurityIsolation(unittest.TestCase):
    """Verify strict multi-user document, chunk, retrieval, and citation isolation."""

    def setUp(self) -> None:
        self.user_a = _user_session("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "alice@example.com", "tok-a")
        self.user_b = _user_session("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "bob@example.com", "tok-b")
        self.sim = _InMemoryRlsSimulator({"tok-a": self.user_a.user_id, "tok-b": self.user_b.user_id})

        self.doc_repo = DocumentRepository(rest_client=self.sim)  # type: ignore[arg-type]
        self.ret_repo = RetrievalRepository(rest_client=self.sim)  # type: ignore[arg-type]

        self.emb = MagicMock()
        self.emb.expected_dimension = 384
        self.emb.embed_texts.side_effect = lambda texts: [[0.04] * 384 for _ in texts]
        self.emb.embed_query.return_value = [0.04] * 384

        def _auth_check(sess: AuthSession | None) -> AuthSession:
            if sess is None:
                raise AuthenticationError("Authentication required.")
            if sess.profile and not sess.profile.is_active:
                raise AccountDisabledError("Disabled user.")
            return sess

        self.ingestion = IngestionService(
            embedding_service=self.emb,
            repository=self.doc_repo,
            auth_validator=_auth_check,
        )
        self.retrieval = RetrievalService(
            embedding_service=self.emb,
            repository=self.ret_repo,
            auth_validator=_auth_check,
        )
        self.llm = MagicMock()
        self.llm.config = OllamaConfig(model_name="qwen2.5:1.5b")
        self.llm.generate_chat.return_value = ("Isolated grounded answer [S1].", 50.0)
        self.rag = RagService(
            retrieval_service=self.retrieval,
            llm_service=self.llm,
            auth_validator=_auth_check,
        )

    def test_cross_user_isolation_upload_list_retrieve_delete_and_citations(self) -> None:
        # User A uploads TXT, User B uploads TXT
        res_a = self.ingestion.ingest_document(
            "alice_notes.txt",
            b"Alice private salary and roadmap details.",
            auth_session=self.user_a,
        )
        res_b = self.ingestion.ingest_document(
            "bob_notes.txt",
            b"Bob private architecture blueprint.",
            auth_session=self.user_b,
        )
        self.assertEqual(res_a.status, "completed")
        self.assertEqual(res_b.status, "completed")
        doc_a_id = res_a.document_id or ""
        doc_b_id = res_b.document_id or ""

        # User A sees only doc A; User B sees only doc B
        list_a = self.ingestion.list_user_documents(self.user_a)
        list_b = self.ingestion.list_user_documents(self.user_b)
        self.assertEqual([d.id for d in list_a], [doc_a_id])
        self.assertEqual([d.id for d in list_b], [doc_b_id])

        # Cross-user get_document by ID returns None
        self.assertIsNone(self.ingestion.get_user_document(self.user_a, doc_b_id))
        self.assertIsNone(self.ingestion.get_user_document(self.user_b, doc_a_id))

        # Cross-user delete_document returns False and preserves document
        self.assertFalse(self.ingestion.delete_user_document(self.user_a, doc_b_id))
        self.assertFalse(self.ingestion.delete_user_document(self.user_b, doc_a_id))
        self.assertIsNotNone(self.ingestion.get_user_document(self.user_b, doc_b_id))

        # Cross-user chunk retrieval by document_id returns 0 results
        cross_ret = self.retrieval.retrieve(
            "Bob blueprint",
            auth_session=self.user_a,
            document_id=doc_b_id,
        )
        self.assertEqual(cross_ret.total_results, 0)

        # RAG answer & citations for User A never include User B's document
        rag_a = self.rag.answer_question("What are my details?", auth_session=self.user_a)
        self.assertEqual(rag_a.status, "success")
        self.assertEqual([c.file_name for c in rag_a.citations], ["alice_notes.txt"])
        self.assertNotIn("bob_notes.txt", [c.file_name for c in rag_a.citations])

        # User A requesting RAG explicitly on User B's doc_id gets no context
        rag_cross = self.rag.answer_question(
            "What is Bob's blueprint?",
            auth_session=self.user_a,
            document_id=doc_b_id,
        )
        self.assertEqual(rag_cross.status, "no_context")
        self.assertEqual(rag_cross.answer, INSUFFICIENT_CONTEXT_ANSWER)
        self.assertEqual(rag_cross.citations, [])

    def test_sql_injection_and_user_id_spoofing_rejected(self) -> None:
        with self.assertRaises(DocumentPersistenceError):
            self.doc_repo.get_document(self.user_a, "1' OR '1'='1")
        with self.assertRaises(DocumentPersistenceError):
            self.doc_repo.delete_document(self.user_a, "'; DROP TABLE documents; --")
        with self.assertRaises(RetrievalValidationError):
            self.retrieval.retrieve("test", auth_session=self.user_a, document_id="1' OR '1'='1")

        # Direct service calls do not accept arbitrary `user_id` override parameter
        with self.assertRaises(TypeError):
            self.ingestion.ingest_document(
                "x.txt",
                b"hello",
                auth_session=self.user_a,
                user_id=self.user_b.user_id,  # type: ignore[call-arg]
            )

    def test_duplicate_detection_isolated_and_disabled_user_blocked_at_db_layer(self) -> None:
        # User A uploads shared_name.txt; User B checking duplicate must NOT see User A's file
        payload = b"Identical file bytes for User A and User B isolation check."
        res_a = self.ingestion.ingest_document("shared_name.txt", payload, auth_session=self.user_a)
        self.assertEqual(res_a.status, "completed")
        self.assertIsNotNone(self.doc_repo.find_completed_document(self.user_a, "shared_name.txt", len(payload)))
        self.assertIsNone(self.doc_repo.find_completed_document(self.user_b, "shared_name.txt", len(payload)))

        # Disabled user whose in-memory session still looks active (is_active=True)
        # MUST still be blocked by DB/RLS even when verify_remote=False!
        self.sim.disabled_uids.add(self.user_a.user_id)
        mock_auth = MagicMock()
        mock_auth.validate_session.side_effect = lambda sess, verify_remote=True: sess
        ret_with_ttl = RetrievalService(
            embedding_service=self.emb,
            repository=self.ret_repo,
            auth_service=mock_auth,
        )
        with self.assertRaises(AccountDisabledError):
            ret_with_ttl.retrieve(
                "shared_name",
                auth_session=self.user_a,
                verify_remote=False,
            )


if __name__ == "__main__":
    unittest.main()
