"""Streamlit entry point for Mini Knowledge AI – Multi-User RAG Assistant."""

from __future__ import annotations

import helpers.http_session
import helpers.transport
import helpers.session
import helpers.date_helper
import helpers.file_helper
import helpers.string_helper
import helpers.validation_helper

import hashlib
import html
import json
import logging
import os
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import streamlit as st
import streamlit.components.v1 as components

from src.config import ConfigurationError, load_resource_limits_config
from src.exceptions import DatabaseError, format_safe_user_error
from src.models.auth import AuthSession, UserProfile
from src.models.document import DocumentRecord, IngestionResult
from src.models.rag import OllamaHealthStatus, RagResponse
from src.observability import collect_system_health, configure_logging
from src.services.auth_service import (
    AccountDisabledError,
    AuthenticationError,
    AuthorizationError,
    AuthService,
    SessionExpiredError,
)
from src.services.document_extractor import sanitize_filename
from src.services.embedding_service import EmbeddingService
from src.services.ingestion_service import IngestionService
from src.services.llm_service import create_llm_service
from src.services.rag_service import RagService
from src.services.retrieval_service import RetrievalService


SESSION_REMOTE_VERIFY_TTL_SECONDS = 60.0
SESSION_COOKIE_NAME = "mka_rag_sid_7f3c"
SESSION_COOKIE_TTL_SECONDS = 86400  # 24 hours
SESSION_STORE_MAX_ENTRIES = 500
MAX_FILES_PER_BATCH = 10
CHAT_MAX_USERS = 100
CHAT_MAX_THREADS_PER_USER = 25
CHAT_MAX_MESSAGES_PER_THREAD = 50
CHAT_TITLE_MAX_CHARS = 36
_ALLOWED_STREAMLIT_SECRET_KEYS: tuple[str, ...] = (
    "APP_ENV",
    "LOG_LEVEL",
    "SUPABASE_URL",
    "SUPABASE_ANON_KEY",
    "SUPABASE_AUTH_TIMEOUT_SECONDS",
    "EMBEDDING_MODEL_NAME",
    "EMBEDDING_QUERY_CACHE_SIZE",
    "MODEL_CACHE_DIR",
    "MAX_UPLOAD_SIZE_MB",
    "MAX_TXT_SIZE_MB",
    "MAX_PDF_PAGES",
    "MAX_EXTRACTED_TEXT_CHARS",
    "MAX_CHUNKS_PER_DOCUMENT",
    "MAX_CHUNK_CHARS",
    "CHUNK_BATCH_SIZE",
    "RETRIEVAL_TOP_K",
    "RETRIEVAL_SIMILARITY_THRESHOLD",
    "RAG_MAX_CONTEXT_CHARS",
    "LLM_PROVIDER",
    "OLLAMA_BASE_URL",
    "OLLAMA_MODEL",
    "OLLAMA_TIMEOUT_SECONDS",
    "GROQ_API_KEY",
    "GROQ_MODEL",
    "GROQ_TIMEOUT_SECONDS",
    "GROQ_MAX_TOKENS",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_TIMEOUT_SECONDS",
    "GEMINI_MAX_TOKENS",
)
configure_logging()
logger = logging.getLogger(__name__)


def _load_streamlit_secrets_into_env() -> None:
    """Populate missing runtime env vars from `st.secrets` (never loading DB admin creds)."""
    try:
        secrets = st.secrets
    except Exception:  # noqa: BLE001
        return
    for key in _ALLOWED_STREAMLIT_SECRET_KEYS:
        if os.getenv(key):
            continue
        try:
            val = secrets.get(key)
        except Exception:  # noqa: BLE001
            continue
        if val is not None and str(val).strip():
            os.environ[key] = str(val).strip()


_CUSTOM_CSS = """
<style>
  .block-container {
    max-width: 960px;
    padding-top: 1.75rem;
    padding-bottom: 4.5rem;
  }
  .mka-hero-badges {
    display: flex;
    flex-wrap: wrap;
    gap: 0.45rem;
    margin: 0.25rem 0 1rem 0;
  }
  .mka-badge {
    display: inline-block;
    padding: 0.22rem 0.65rem;
    font-size: 0.78rem;
    font-weight: 500;
    border-radius: 999px;
    background: rgba(99, 102, 241, 0.14);
    border: 1px solid rgba(99, 102, 241, 0.35);
    color: #C7D2FE;
  }
  .mka-badge-green {
    background: rgba(16, 185, 129, 0.14);
    border-color: rgba(16, 185, 129, 0.35);
    color: #A7F3D0;
  }
  .mka-role-pill {
    display: inline-block;
    padding: 0.12rem 0.5rem;
    font-size: 0.7rem;
    font-weight: 600;
    letter-spacing: 0.04em;
    border-radius: 999px;
    background: rgba(99, 102, 241, 0.18);
    border: 1px solid rgba(99, 102, 241, 0.4);
    color: #E0E7FF;
  }
  .mka-role-admin {
    background: rgba(245, 158, 11, 0.18);
    border-color: rgba(245, 158, 11, 0.45);
    color: #FDE68A;
  }
  .mka-source-card {
    padding: 0.55rem 0.8rem;
    margin-bottom: 0.45rem;
    border-radius: 0.5rem;
    background: rgba(30, 41, 59, 0.55);
    border-left: 3px solid #6366F1;
  }
  .mka-source-head {
    font-size: 0.86rem;
    font-weight: 600;
    color: #E2E8F0;
    margin-bottom: 0.2rem;
  }
  .mka-sim-pill {
    display: inline-block;
    padding: 0.05rem 0.45rem;
    margin-left: 0.35rem;
    font-size: 0.72rem;
    font-weight: 600;
    border-radius: 999px;
    background: rgba(16, 185, 129, 0.18);
    color: #6EE7B7;
  }
  .mka-source-excerpt {
    font-size: 0.8rem;
    color: #94A3B8;
    line-height: 1.4;
  }
  .mka-source-link {
    display: inline-block;
    float: right;
    padding: 0.08rem 0.55rem;
    font-size: 0.72rem;
    font-weight: 600;
    border-radius: 999px;
    background: rgba(99, 102, 241, 0.22);
    border: 1px solid rgba(99, 102, 241, 0.5);
    color: #E0E7FF !important;
    text-decoration: none !important;
  }
  .mka-source-link:hover {
    background: rgba(99, 102, 241, 0.4);
    color: #FFFFFF !important;
  }
  .mka-viewer-chunk {
    padding: 0.75rem 0.9rem;
    margin-bottom: 0.75rem;
    border-radius: 0.55rem;
    background: rgba(17, 26, 46, 0.8);
    border: 1px solid rgba(148, 163, 184, 0.18);
  }
  .mka-viewer-chunk-target {
    background: rgba(99, 102, 241, 0.14);
    border: 1px solid #6366F1;
    border-left: 4px solid #6366F1;
    box-shadow: 0 0 0 2px rgba(99, 102, 241, 0.18);
  }
  .mka-viewer-meta {
    font-size: 0.76rem;
    font-weight: 600;
    color: #A5B4FC;
    margin-bottom: 0.4rem;
  }
  .mka-viewer-line {
    display: flex;
    gap: 0.75rem;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.8rem;
    line-height: 1.5;
    color: #E2E8F0;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .mka-viewer-ln {
    min-width: 2.8rem;
    text-align: right;
    color: #64748B;
    user-select: none;
    flex-shrink: 0;
  }
  .mka-metrics-line {
    font-size: 0.75rem;
    color: #94A3B8;
    margin-top: 0.25rem;
  }
  [data-testid="stChatMessage"] p {
    line-height: 1.58;
  }
  [data-testid="stChatMessage"] ul,
  [data-testid="stChatMessage"] ol {
    margin-top: 0.25rem;
    margin-bottom: 0.55rem;
    padding-left: 1.35rem;
  }
  [data-testid="stChatMessage"] li {
    margin-bottom: 0.28rem;
    line-height: 1.52;
  }
  [data-testid="stChatMessage"] table {
    width: 100%;
    border-collapse: collapse;
    margin: 0.5rem 0 0.7rem 0;
    font-size: 0.88rem;
  }
  [data-testid="stChatMessage"] th,
  [data-testid="stChatMessage"] td {
    padding: 0.45rem 0.65rem;
    border: 1px solid rgba(148, 163, 184, 0.22);
    text-align: left;
  }
  [data-testid="stChatMessage"] th {
    background: rgba(99, 102, 241, 0.16);
    color: #E2E8F0;
    font-weight: 600;
  }
  [data-testid="stChatMessage"] tr:nth-child(even) td {
    background: rgba(30, 41, 59, 0.35);
  }
  .mka-auth-note {
    font-size: 0.86rem;
    color: #94A3B8;
    margin-bottom: 0.65rem;
  }
</style>
"""


def _inject_custom_styles() -> None:
    """Apply lightweight theme polish for portfolio-grade readability and layout."""
    st.markdown(_CUSTOM_CSS, unsafe_allow_html=True)


def _render_hero_badges(provider_label: str | None = None) -> None:
    """Render compact architecture stack pills under the main title."""
    llm_pill = f"{provider_label} LLM" if provider_label else "Configurable LLM"
    st.markdown(
        '<div class="mka-hero-badges">'
        '<span class="mka-badge mka-badge-green">Multi-User RLS</span>'
        '<span class="mka-badge">all-MiniLM-L6-v2 (384-d)</span>'
        '<span class="mka-badge">pgvector HNSW</span>'
        '<span class="mka-badge">Neo4j GraphRAG</span>'
        f'<span class="mka-badge">{llm_pill}</span>'
        '<span class="mka-badge">Verified Citations</span>'
        "</div>",
        unsafe_allow_html=True,
    )


def _format_file_size(num_bytes: int | None) -> str:
    """Format byte count into human-readable B, KB, or MB text."""
    if num_bytes is None:
        return "Unknown"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _format_chat_title(text: str) -> str:
    compact = " ".join(text.split())
    if not compact:
        return "New Chat"
    if len(compact) <= CHAT_TITLE_MAX_CHARS:
        return compact
    return compact[: CHAT_TITLE_MAX_CHARS - 1].rstrip() + "…"


class _UserChatHistoryStore:
    """Thread-safe, bounded, strictly user-scoped conversation history store.

    Every thread belongs exclusively to one `user_id` so conversations can never
    leak across users. Survives browser refreshes (`F5`) on the active server.
    """

    def __init__(
        self,
        *,
        max_users: int = CHAT_MAX_USERS,
        max_threads_per_user: int = CHAT_MAX_THREADS_PER_USER,
        max_messages_per_thread: int = CHAT_MAX_MESSAGES_PER_THREAD,
    ) -> None:
        self._lock = threading.RLock()
        self._users: OrderedDict[str, OrderedDict[str, dict[str, Any]]] = OrderedDict()
        self._max_users = max_users
        self._max_threads = max_threads_per_user
        self._max_messages = max_messages_per_thread

    def _user_bucket(self, user_id: str) -> OrderedDict[str, dict[str, Any]]:
        bucket = self._users.get(user_id)
        if bucket is None:
            bucket = OrderedDict()
            self._users[user_id] = bucket
            while len(self._users) > self._max_users:
                self._users.popitem(last=False)
        else:
            self._users.move_to_end(user_id)
        return bucket

    def create_thread(self, user_id: str, *, title: str = "New Chat") -> str:
        tid = secrets.token_hex(4)
        with self._lock:
            bucket = self._user_bucket(user_id)
            bucket[tid] = {
                "id": tid,
                "title": title,
                "messages": [],
                "updated_at": time.time(),
            }
            bucket.move_to_end(tid)
            while len(bucket) > self._max_threads:
                bucket.popitem(last=False)
        return tid

    def list_threads(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            bucket = self._users.get(user_id)
            if not bucket:
                return []
            return [
                {
                    "id": t["id"],
                    "title": t["title"],
                    "message_count": len(t["messages"]),
                    "updated_at": t["updated_at"],
                }
                for t in reversed(list(bucket.values()))
            ]

    def get_messages(self, user_id: str, thread_id: str) -> list[dict[str, Any]] | None:
        with self._lock:
            bucket = self._users.get(user_id)
            if not bucket or thread_id not in bucket:
                return None
            return list(bucket[thread_id]["messages"])

    def save_messages(self, user_id: str, thread_id: str, messages: list[dict[str, Any]]) -> None:
        trimmed = list(messages[-self._max_messages :])
        with self._lock:
            bucket = self._user_bucket(user_id)
            thread = bucket.get(thread_id)
            if thread is None:
                thread = {
                    "id": thread_id,
                    "title": "New Chat",
                    "messages": [],
                    "updated_at": time.time(),
                }
                bucket[thread_id] = thread
            thread["messages"] = trimmed
            if thread["title"] == "New Chat":
                first_user = next(
                    (m.get("content", "") for m in trimmed if m.get("role") == "user" and m.get("content")),
                    "",
                )
                if first_user:
                    thread["title"] = _format_chat_title(str(first_user))
            thread["updated_at"] = time.time()
            bucket.move_to_end(thread_id)

    def clear_thread(self, user_id: str, thread_id: str) -> None:
        with self._lock:
            bucket = self._users.get(user_id)
            if bucket and thread_id in bucket:
                bucket[thread_id]["messages"] = []
                bucket[thread_id]["title"] = "New Chat"
                bucket[thread_id]["updated_at"] = time.time()

    def delete_thread(self, user_id: str, thread_id: str) -> None:
        with self._lock:
            bucket = self._users.get(user_id)
            if bucket:
                bucket.pop(thread_id, None)


@st.cache_resource
def get_chat_history_store() -> _UserChatHistoryStore:
    """Return process-wide bounded per-user chat history store."""
    return _UserChatHistoryStore()


def _ensure_active_chat_thread(user_id: str) -> str:
    """Ensure the authenticated user always has an active conversation loaded in session state."""
    store = get_chat_history_store()
    active_id = st.session_state.get("active_chat_id")
    if isinstance(active_id, str) and active_id:
        existing_msgs = store.get_messages(user_id, active_id)
        if existing_msgs is not None:
            if "chat_messages" not in st.session_state:
                st.session_state["chat_messages"] = existing_msgs
            return active_id

    threads = store.list_threads(user_id)
    if threads:
        latest_id = str(threads[0]["id"])
        st.session_state["active_chat_id"] = latest_id
        st.session_state["chat_messages"] = store.get_messages(user_id, latest_id) or []
        return latest_id

    new_id = store.create_thread(user_id)
    st.session_state["active_chat_id"] = new_id
    st.session_state["chat_messages"] = []
    return new_id


@st.cache_resource
def get_shared_embedding_service() -> EmbeddingService:
    """Create and cache a single stateless EmbeddingService shared across users."""
    return EmbeddingService()


@st.cache_resource
def get_auth_service() -> AuthService:
    """Create and cache a stateless AuthService (no user tokens stored on instance)."""
    return AuthService()


@st.cache_resource
def get_graph_client() -> Any | None:
    """Create and cache a lazy Neo4jClient (returns None if disabled or unconfigured)."""
    try:
        from src.graph.graph_config import GraphConfig
        from src.graph.neo4j_client import Neo4jClient

        cfg = GraphConfig.from_env()
        if not cfg.enabled or not cfg.password:
            return None
        return Neo4jClient(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Graph client unavailable (%s); Vector RAG remains active.", type(exc).__name__)
        return None


@st.cache_resource
def get_ingestion_service() -> IngestionService:
    """Create and cache a stateless IngestionService with validated resource limits."""
    limits = load_resource_limits_config(load_env=True)
    graph_client = get_graph_client()
    graph_ing = None
    graph_del = None
    if graph_client is not None:
        try:
            from src.graph.entity_extractor import OllamaEntityExtractor
            from src.graph.graph_deletion_service import GraphDeletionService
            from src.graph.graph_ingestion_service import GraphIngestionService
            from src.graph.graph_repository import GraphRepository

            repo = GraphRepository(graph_client)
            extractor = OllamaEntityExtractor(create_llm_service())
            graph_ing = GraphIngestionService(
                repository=repo,
                extractor=extractor,
                extraction_version=graph_client.config.extraction_version,
            )
            graph_del = GraphDeletionService(repo)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Graph ingestion hooks skipped (%s).", type(exc).__name__)
    return IngestionService(
        embedding_service=get_shared_embedding_service(),
        auth_service=get_auth_service(),
        resource_limits=limits,
        graph_ingestion_service=graph_ing,
        graph_deletion_service=graph_del,
    )


@st.cache_resource
def get_graph_retrieval_service() -> Any | None:
    """Create and cache a GraphRetrievalService with PostgreSQL RLS ownership validation."""
    graph_client = get_graph_client()
    if graph_client is None:
        return None
    try:
        from src.graph.graph_repository import GraphRepository
        from src.graph.graph_retrieval_service import GraphRetrievalService

        ingestion_svc = get_ingestion_service()
        repo = GraphRepository(graph_client)
        return GraphRetrievalService(
            repository=repo,
            chunk_fetcher=lambda sess, doc_id: ingestion_svc.get_user_document_chunks(
                sess,
                doc_id,
                verify_remote=False,
            ),
            max_hops=graph_client.config.max_hops,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Graph retrieval service unavailable (%s).", type(exc).__name__)
        return None


@st.cache_resource
def get_rag_service() -> RagService:
    """Create and cache a stateless RagService reusing the shared EmbeddingService."""
    embedding_service = get_shared_embedding_service()
    auth_service = get_auth_service()
    retrieval_service = RetrievalService(
        embedding_service=embedding_service,
        auth_service=auth_service,
        graph_retrieval_service=get_graph_retrieval_service(),
    )
    llm_service = create_llm_service()
    return RagService(
        retrieval_service=retrieval_service,
        llm_service=llm_service,
        auth_service=auth_service,
    )


def _session_token_fingerprint(session: AuthSession) -> str:
    """Return a short non-reversible SHA-256 fingerprint of the current access token."""
    return hashlib.sha256(session.access_token.encode("utf-8")).hexdigest()[:16]


class _OpaqueSessionStore:
    """Thread-safe bounded server-side session registry backing Supabase Auth cookies.

    Maps a random 256-bit opaque cookie handle (`mka_rag_sid_7f3c`) to the real
    Supabase `AuthSession` (access + refresh tokens strictly in server memory).
    Provides per-handle locks so simultaneous multi-tab token refreshes cannot
    race and invalidate rotated Supabase refresh tokens.
    """

    def __init__(self, *, max_entries: int = SESSION_STORE_MAX_ENTRIES, ttl_seconds: int = SESSION_COOKIE_TTL_SECONDS) -> None:
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, tuple[AuthSession, float]] = OrderedDict()
        self._refresh_locks: dict[str, threading.Lock] = {}
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds

    def create(self, session: AuthSession) -> str:
        sid = secrets.token_urlsafe(32)
        self.put(sid, session)
        return sid

    def put(self, sid: str, session: AuthSession) -> None:
        if not sid:
            return
        expires = time.monotonic() + self._ttl_seconds
        with self._lock:
            self._entries[sid] = (session, expires)
            self._entries.move_to_end(sid)
            self._refresh_locks.setdefault(sid, threading.Lock())
            while len(self._users_overflow_check()) > self._max_entries:
                evicted_sid, _ = self._entries.popitem(last=False)
                self._refresh_locks.pop(evicted_sid, None)

    def _users_overflow_check(self) -> OrderedDict[str, tuple[AuthSession, float]]:
        return self._entries

    def get(self, sid: str | None) -> AuthSession | None:
        if not sid or not isinstance(sid, str):
            return None
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(sid)
            if item is None:
                return None
            session, expires = item
            if now >= expires:
                self._entries.pop(sid, None)
                self._refresh_locks.pop(sid, None)
                return None
            self._entries.move_to_end(sid)
            return session

    def get_refresh_lock(self, sid: str) -> threading.Lock:
        with self._lock:
            lock = self._refresh_locks.get(sid)
            if lock is None:
                lock = threading.Lock()
                self._refresh_locks[sid] = lock
            return lock

    def delete(self, sid: str | None) -> None:
        if not sid:
            return
        with self._lock:
            self._entries.pop(sid, None)
            self._refresh_locks.pop(sid, None)


@st.cache_resource
def get_opaque_session_store() -> _OpaqueSessionStore:
    """Return process-wide bounded store mapping opaque `mka_sid` cookie handles to sessions."""
    return _OpaqueSessionStore()


class _OriginalDocumentStore:
    """Bounded in-memory cache of uploaded PDF/TXT bytes keyed strictly by (user_id, document_id).

    Only served AFTER PostgreSQL RLS confirms the caller owns `document_id`.
    """

    def __init__(self, *, max_entries: int = 20, max_total_bytes: int = 40 * 1024 * 1024) -> None:
        self._lock = threading.RLock()
        self._entries: OrderedDict[tuple[str, str], tuple[str, str, bytes]] = OrderedDict()
        self._total_bytes = 0
        self._max_entries = max_entries
        self._max_total_bytes = max_total_bytes

    def put(self, user_id: str, document_id: str, file_name: str, file_type: str, data: bytes) -> None:
        if not user_id or not document_id or not data or len(data) > self._max_total_bytes:
            return
        key = (user_id, document_id)
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes -= len(old[2])
            self._entries[key] = (file_name, file_type.lower(), bytes(data))
            self._total_bytes += len(data)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries or self._total_bytes > self._max_total_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes -= len(evicted[2])

    def get(self, user_id: str, document_id: str) -> tuple[str, str, bytes] | None:
        with self._lock:
            item = self._entries.get((user_id, document_id))
            if item is not None:
                self._entries.move_to_end((user_id, document_id))
            return item

    def delete(self, user_id: str, document_id: str) -> None:
        with self._lock:
            old = self._entries.pop((user_id, document_id), None)
            if old is not None:
                self._total_bytes -= len(old[2])


@st.cache_resource
def get_original_document_store() -> _OriginalDocumentStore:
    """Return process-wide bounded original-file preview cache (RLS-gated on read)."""
    return _OriginalDocumentStore()


def _get_cookie_controller() -> Any | None:
    """Create a per-run CookieController bound to the app origin (safe on Streamlit Cloud)."""
    try:
        from streamlit_cookies_controller import CookieController

        return CookieController(key="mka_cookies_state")
    except Exception:  # noqa: BLE001
        return None


def _is_https_request() -> bool:
    """Detect HTTPS on Streamlit Cloud while allowing plain HTTP localhost development."""
    try:
        url = str(getattr(st.context, "url", "") or "").lower()
        if url.startswith("https://"):
            return True
        if url.startswith("http://"):
            return False
    except Exception:  # noqa: BLE001
        pass
    return os.getenv("APP_ENV", "development").strip().lower() == "production"


def _read_session_cookie(controller: Any | None = None) -> str | None:
    """Read opaque Supabase session handle from HTTP headers, falling back to CookieController."""
    try:
        raw = st.context.cookies.get(SESSION_COOKIE_NAME)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    except Exception:  # noqa: BLE001
        pass

    if controller is not None:
        try:
            raw_cc = controller.get(SESSION_COOKIE_NAME)
            if isinstance(raw_cc, str) and raw_cc.strip():
                return raw_cc.strip()
        except Exception:  # noqa: BLE001
            pass
    return None


def _emit_pending_cookie_action(controller: Any | None = None) -> None:
    """Flush deferred cookie set/clear through same-origin CookieController after rerun."""
    action = st.session_state.pop("pending_cookie_action", None)
    if not isinstance(action, tuple) or len(action) != 2:
        return
    op, value = action
    is_secure = _is_https_request()

    if controller is not None:
        try:
            if op == "set" and value:
                controller.set(
                    SESSION_COOKIE_NAME,
                    str(value),
                    path="/",
                    max_age=SESSION_COOKIE_TTL_SECONDS,
                    secure=is_secure,
                    same_site="lax",
                )
                return
            if op == "clear":
                try:
                    controller.remove(
                        SESSION_COOKIE_NAME,
                        path="/",
                        secure=is_secure,
                        same_site="lax",
                    )
                except KeyError:
                    pass
                return
        except Exception as exc:  # noqa: BLE001
            logger.debug("CookieController action failed (%s); falling back.", type(exc).__name__)

    # Fallback JS only when CookieController is unavailable.
    if op == "set" and value:
        safe_name = json.dumps(SESSION_COOKIE_NAME)
        safe_val = json.dumps(value)
        js = (
            "<script>"
            "(function(){try{"
            "var target=window.parent&&window.parent.document?window.parent.document:document;"
            "var sec=window.location.protocol==='https:'?'; Secure':'';"
            f"target.cookie={safe_name}+'='+encodeURIComponent({safe_val})+'; path=/; max-age={SESSION_COOKIE_TTL_SECONDS}; SameSite=Lax'+sec;"
            "}catch(e){}})();"
            "</script>"
        )
        components.html(js, height=0, width=0)
    elif op == "clear":
        safe_name = json.dumps(SESSION_COOKIE_NAME)
        js = (
            "<script>"
            "(function(){try{"
            "var target=window.parent&&window.parent.document?window.parent.document:document;"
            "var sec=window.location.protocol==='https:'?'; Secure':'';"
            f"target.cookie={safe_name}+'=; path=/; max-age=0; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax'+sec;"
            "}catch(e){}})();"
            "</script>"
        )
        components.html(js, height=0, width=0)


def _persist_session_cookie(session: AuthSession) -> None:
    """Create or update the server-side opaque session handle and queue browser cookie write."""
    store = get_opaque_session_store()
    existing_sid = st.session_state.get("opaque_session_id")
    if isinstance(existing_sid, str) and existing_sid:
        store.put(existing_sid, session)
    else:
        existing_sid = store.create(session)
        st.session_state["opaque_session_id"] = existing_sid
    st.session_state["pending_cookie_action"] = ("set", existing_sid)
    st.session_state["auth_event"] = "SIGNED_IN"


def _clear_persisted_session_cookie() -> None:
    """Delete server-side opaque session handle and queue browser cookie deletion."""
    store = get_opaque_session_store()
    sid = st.session_state.pop("opaque_session_id", None) or _read_session_cookie()
    if sid:
        store.delete(sid)
    st.session_state["pending_cookie_action"] = ("clear", "")


def _reset_user_session_data(*, clear_auth: bool = False) -> None:
    """Clear all user-scoped session state so data can never leak across users."""
    keys_to_clear = [
        "chat_messages",
        "active_chat_id",
        "cached_documents",
        "cached_documents_owner_id",
        "cached_documents_error",
        "last_upload_signature",
        "last_upload_signatures",
        "last_ingestion_result",
        "last_batch_results",
        "pending_quick_prompt",
        "uploader_nonce",
        "doc_action_notice",
        "session_owner_user_id",
    ]
    if clear_auth:
        keys_to_clear.extend(
            ["auth_session", "auth_session_validated_at", "auth_session_token_fp"]
        )
        _clear_persisted_session_cookie()
    for key in keys_to_clear:
        st.session_state.pop(key, None)


def _mark_session_remotely_verified(session: AuthSession) -> None:
    """Record TTL timestamp bound strictly to the authenticated user_id and token fingerprint."""
    st.session_state["auth_session_validated_at"] = time.monotonic()
    st.session_state["auth_session_token_fp"] = _session_token_fingerprint(session)


def _should_verify_session_remotely(session: AuthSession) -> bool:
    """Return True when remote session verification TTL has elapsed, token changed, or expired."""
    if session.is_expired():
        return True
    prev_owner = st.session_state.get("session_owner_user_id")
    if prev_owner is not None and prev_owner != session.user_id:
        return True
    prev_fp = st.session_state.get("auth_session_token_fp")
    if not isinstance(prev_fp, str) or prev_fp != _session_token_fingerprint(session):
        return True
    last_checked = st.session_state.get("auth_session_validated_at")
    if not isinstance(last_checked, (int, float)):
        return True
    return (time.monotonic() - float(last_checked)) >= SESSION_REMOTE_VERIFY_TTL_SECONDS


def _ensure_session_isolation(session: AuthSession) -> None:
    """Ensure switching users within the same browser wipes prior user state."""
    prev_owner = st.session_state.get("session_owner_user_id")
    if prev_owner != session.user_id:
        _reset_user_session_data(clear_auth=False)
        st.session_state["session_owner_user_id"] = session.user_id


def _load_documents_cached(
    service: IngestionService,
    session: AuthSession,
    *,
    force_refresh: bool = False,
) -> tuple[list[DocumentRecord], str | None]:
    """Load only the authenticated user's documents, keyed strictly by user_id."""
    cache_owner = st.session_state.get("cached_documents_owner_id")
    if (
        not force_refresh
        and cache_owner == session.user_id
        and "cached_documents" in st.session_state
    ):
        return st.session_state["cached_documents"], st.session_state.get("cached_documents_error")

    try:
        docs = service.list_user_documents(session, limit=50, verify_remote=False)
        st.session_state["cached_documents"] = docs
        st.session_state["cached_documents_owner_id"] = session.user_id
        st.session_state["cached_documents_error"] = None
        return docs, None
    except (AuthenticationError, AccountDisabledError) as exc:
        _reset_user_session_data(clear_auth=True)
        st.session_state["auth_notice"] = str(exc)
        return [], str(exc)
    except (ConfigurationError, DatabaseError) as exc:
        err = f"Unable to load ingested documents: {format_safe_user_error(exc, default_message='Database request failed.')}"
        st.session_state["cached_documents"] = []
        st.session_state["cached_documents_owner_id"] = session.user_id
        st.session_state["cached_documents_error"] = err
        return [], err
    except Exception as exc:  # noqa: BLE001
        logger.warning("Unexpected error loading documents (%s).", type(exc).__name__)
        err = "Unable to load ingested documents due to an unexpected internal error."
        st.session_state["cached_documents"] = []
        st.session_state["cached_documents_owner_id"] = session.user_id
        st.session_state["cached_documents_error"] = err
        return [], err


def _render_auth_screen(auth_service: AuthService) -> None:
    """Render Sign In, Sign Up, and Reset Password tabs for unauthenticated visitors."""
    if st.session_state.get("auth_notice"):
        st.warning(st.session_state.pop("auth_notice"))

    with st.container(border=True):
        st.markdown(
            '<div class="mka-auth-note">'
            "Sign in to access your private workspace, upload PDF or TXT files, "
            "and ask grounded questions with verified source citations."
            "</div>",
            unsafe_allow_html=True,
        )
        signin_tab, signup_tab, reset_tab = st.tabs(["Sign In", "Sign Up", "Reset Password"])

    with signin_tab:
        with st.form("signin_form", clear_on_submit=False):
            email = st.text_input("Email", key="signin_email")
            password = st.text_input("Password", type="password", key="signin_password")
            submitted = st.form_submit_button("Sign In", type="primary")

        if submitted:
            with st.spinner("Signing in..."):
                try:
                    session = auth_service.sign_in(email, password)
                except (AuthenticationError, AccountDisabledError, ConfigurationError) as exc:
                    st.error(str(exc))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Unexpected sign-in error (%s).", type(exc).__name__)
                    st.error("Unable to sign in right now. Please verify your configuration and try again.")
                else:
                    _reset_user_session_data(clear_auth=True)
                    st.session_state["auth_session"] = session
                    st.session_state["session_owner_user_id"] = session.user_id
                    _mark_session_remotely_verified(session)
                    _persist_session_cookie(session)
                    st.rerun()

    with signup_tab:
        with st.form("signup_form", clear_on_submit=False):
            full_name = st.text_input("Full Name", key="signup_full_name")
            reg_email = st.text_input("Email", key="signup_email")
            reg_password = st.text_input("Password (min 6 chars)", type="password", key="signup_password")
            reg_confirm = st.text_input("Confirm Password", type="password", key="signup_confirm")
            reg_submitted = st.form_submit_button("Create Account", type="primary")

        if reg_submitted:
            if reg_password != reg_confirm:
                st.error("Passwords do not match.")
            else:
                with st.spinner("Creating account..."):
                    try:
                        session, message = auth_service.sign_up(
                            reg_email,
                            reg_password,
                            full_name=full_name,
                        )
                    except (AuthenticationError, AccountDisabledError, ConfigurationError) as exc:
                        st.error(str(exc))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Unexpected sign-up error (%s).", type(exc).__name__)
                        st.error("Unable to create account right now. Please try again.")
                    else:
                        if session is not None:
                            _reset_user_session_data(clear_auth=True)
                            st.session_state["auth_session"] = session
                            st.session_state["session_owner_user_id"] = session.user_id
                            _mark_session_remotely_verified(session)
                            _persist_session_cookie(session)
                            st.rerun()
                        else:
                            st.success(message)

    with reset_tab:
        with st.form("reset_form", clear_on_submit=False):
            reset_email = st.text_input("Account Email", key="reset_email")
            reset_submitted = st.form_submit_button("Send Password Reset Link")

        if reset_submitted:
            with st.spinner("Requesting password reset..."):
                try:
                    msg = auth_service.request_password_reset(reset_email)
                except (AuthenticationError, ConfigurationError) as exc:
                    st.error(str(exc))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Unexpected password reset error (%s).", type(exc).__name__)
                    st.error("Unable to request password reset right now. Please try again.")
                else:
                    st.success(msg)


def _render_ingestion_summary(result: IngestionResult) -> None:
    """Display structured summary metrics for the most recent ingestion attempt."""
    st.subheader("Document Processing Summary")

    if result.status == "completed":
        if result.is_duplicate:
            st.info(
                f"'{result.file_name}' was already ingested previously; duplicate write skipped."
            )
        else:
            st.success(f"Successfully ingested '{result.file_name}' into your private workspace.")
    else:
        st.error(result.error_message or "Document ingestion failed.")

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Pages Extracted", result.page_count)
    col2.metric("Chunks Generated", result.chunk_count)
    col3.metric("Embedding Dim", result.embedding_dimension)
    col4.metric("Status", result.status.capitalize())

    graph_part = f" | Graph: `{result.graph_status}`" if getattr(result, "graph_status", None) else ""
    st.caption(
        f"File: `{result.file_name}` | "
        f"Document ID: `{result.document_id or 'N/A'}` | "
        f"Duration: `{result.duration_seconds:.2f}s`{graph_part}"
    )


def _render_ingested_documents(
    service: IngestionService,
    session: AuthSession,
) -> list[DocumentRecord]:
    """Render and manage only the authenticated user's documents."""
    header_col, action_col = st.columns([4, 1])
    header_col.subheader("Your Documents")
    refresh_clicked = action_col.button("Refresh", key="refresh_documents_btn")

    if st.session_state.get("doc_action_notice"):
        st.success(st.session_state.pop("doc_action_notice"))

    documents, load_error = _load_documents_cached(
        service,
        session,
        force_refresh=refresh_clicked,
    )
    if load_error:
        st.warning(load_error)
        return []

    if not documents:
        st.info("You have not uploaded any documents yet.")
        return []

    total_chunks = sum(int(d.chunk_count or 0) for d in documents)
    total_bytes = sum(int(d.file_size or 0) for d in documents)
    k1, k2, k3 = st.columns(3)
    k1.metric("Documents", len(documents))
    k2.metric("Indexed Chunks", total_chunks)
    k3.metric("Total Storage", _format_file_size(total_bytes))

    rows = [
        {
            "Document Name": doc.file_name,
            "Type": doc.file_type.upper(),
            "Size": _format_file_size(doc.file_size),
            "Chunks": doc.chunk_count,
            "Status": doc.status,
            "Created At": doc.created_at.strftime("%Y-%m-%d %H:%M UTC"),
            "Document ID": doc.id,
        }
        for doc in documents
    ]
    st.dataframe(rows, width="stretch", hide_index=True)

    with st.expander("Delete a Document"):
        doc_options = {f"{d.file_name} ({d.id[:8]})": d.id for d in documents}
        selected_label = st.selectbox(
            "Select document to delete",
            options=list(doc_options.keys()),
            key="delete_doc_select",
        )
        if st.button("Delete Selected Document", key="delete_doc_btn"):
            target_id = doc_options[selected_label]
            try:
                deleted = service.delete_user_document(session, target_id, verify_remote=False)
            except (AuthenticationError, AuthorizationError, AccountDisabledError) as exc:
                if isinstance(exc, (SessionExpiredError, AccountDisabledError, AuthenticationError)):
                    _reset_user_session_data(clear_auth=True)
                    st.session_state["auth_notice"] = str(exc)
                    st.rerun()
                st.error(str(exc))
            except DatabaseError as exc:
                st.error(format_safe_user_error(exc, default_message="Unable to delete document."))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Unexpected document delete error (%s).", type(exc).__name__)
                st.error("Unable to delete document due to an unexpected internal error.")
            else:
                if deleted:
                    last_res: IngestionResult | None = st.session_state.get("last_ingestion_result")
                    if last_res is not None and last_res.document_id == target_id:
                        st.session_state.pop("last_ingestion_result", None)
                    st.session_state.pop("last_upload_signature", None)
                    sig_map = st.session_state.get("last_upload_signatures")
                    if isinstance(sig_map, dict):
                        stale_keys = [k for k, res in sig_map.items() if res.document_id == target_id]
                        for k in stale_keys:
                            sig_map.pop(k, None)
                    batch_res = st.session_state.get("last_batch_results")
                    if isinstance(batch_res, list):
                        st.session_state["last_batch_results"] = [
                            r for r in batch_res if r.document_id != target_id
                        ]
                    st.session_state["doc_action_notice"] = "Document deleted."
                    get_original_document_store().delete(session.user_id, target_id)
                    _load_documents_cached(service, session, force_refresh=True)
                    st.rerun()
                else:
                    st.warning("Document not found or already deleted.")

    return documents


def _build_source_viewer_url(
    document_id: str | None,
    chunk_index: int | None,
    page_number: int | None,
) -> str | None:
    """Build a safe relative query-param URL opening the RLS-enforced source viewer."""
    if not document_id or not isinstance(document_id, str):
        return None
    params: dict[str, str] = {"doc": document_id.strip()}
    if isinstance(chunk_index, int) and not isinstance(chunk_index, bool) and chunk_index >= 0:
        params["chunk"] = str(chunk_index)
    if isinstance(page_number, int) and not isinstance(page_number, bool) and page_number > 0:
        params["page"] = str(page_number)
    return "?" + urlencode(params)


def _render_citations(citations: list[dict[str, Any]]) -> None:
    """Render verified source citations with clickable new-tab Source Viewer links."""
    if not citations:
        return

    with st.expander(f"Verified Sources ({len(citations)})", expanded=True):
        for cite in citations:
            safe_id = html.escape(str(cite["citation_id"]), quote=True)
            safe_label = html.escape(str(cite["label"]), quote=True)
            safe_excerpt = html.escape(str(cite["excerpt"]), quote=True)
            viewer_url = _build_source_viewer_url(
                cite.get("document_id"),
                cite.get("chunk_index"),
                cite.get("page_number"),
            )
            link_html = (
                f'<a class="mka-source-link" href="{html.escape(viewer_url, quote=True)}" '
                f'target="_blank" rel="noopener noreferrer">Open Source ↗</a>'
                if viewer_url
                else ""
            )
            st.markdown(
                f'<div class="mka-source-card">'
                f'<div class="mka-source-head">{link_html}[{safe_id}] {safe_label}'
                f'<span class="mka-sim-pill">{cite["similarity"]:.2f} match</span></div>'
                f'<div class="mka-source-excerpt">{safe_excerpt}</div>'
                f"</div>",
                unsafe_allow_html=True,
            )


def _render_source_viewer(
    ingestion_service: IngestionService,
    session: AuthSession,
    raw_doc_id: str,
    raw_chunk: str | None = None,
    raw_page: str | None = None,
) -> None:
    """Render an authenticated, RLS-enforced chunk & line viewer with auto-scroll to target."""
    if st.button("← Back to Assistant", key="viewer_back_btn"):
        st.query_params.clear()
        st.rerun()

    try:
        clean_doc_id = str(uuid.UUID(raw_doc_id.strip()))
    except (ValueError, AttributeError):
        st.warning("Invalid source document reference.")
        return

    target_chunk: int | None = None
    if raw_chunk is not None and str(raw_chunk).strip().isdigit():
        target_chunk = int(str(raw_chunk).strip())
    target_page: int | None = None
    if raw_page is not None and str(raw_page).strip().isdigit():
        target_page = int(str(raw_page).strip())

    try:
        doc = ingestion_service.get_user_document(session, clean_doc_id, verify_remote=False)
        chunks = ingestion_service.get_user_document_chunks(session, clean_doc_id, verify_remote=False) if doc else []
    except (AuthenticationError, AuthorizationError, AccountDisabledError) as exc:
        _reset_user_session_data(clear_auth=True)
        st.session_state["auth_notice"] = str(exc)
        st.rerun()
        return
    except DatabaseError as exc:
        st.error(format_safe_user_error(exc, default_message="Unable to load source document."))
        return

    if doc is None or not chunks:
        st.warning("Document not found or you do not have permission to view it.")
        return

    target_desc = []
    if target_page is not None:
        target_desc.append(f"Page {target_page}")
    if target_chunk is not None:
        target_desc.append(f"Chunk {target_chunk}")
    st.subheader(f"Source Document: {doc.file_name}")
    badge_txt = f"Highlighted target: {', '.join(target_desc)}" if target_desc else "Full indexed text"
    st.caption(f"{doc.file_type.upper()} • {_format_file_size(doc.file_size)} • {len(chunks)} chunks • {badge_txt}")

    # Serve original PDF/TXT preview & download ONLY after PostgreSQL RLS above verified ownership.
    orig = get_original_document_store().get(session.user_id, clean_doc_id)
    reconstructed_text = "\n\n".join(str(ch.get("content", "")) for ch in chunks)
    if orig is not None:
        orig_name, orig_type, orig_bytes = orig
        mime = "application/pdf" if orig_type == "pdf" else "text/plain; charset=utf-8"
        st.download_button(
            f"Download Original {orig_type.upper()} ({orig_name})",
            data=orig_bytes,
            file_name=orig_name,
            mime=mime,
            key="viewer_download_orig_btn",
        )
        if orig_type == "pdf":
            import base64

            b64_pdf = base64.b64encode(orig_bytes).decode("ascii")
            page_hash = f"#page={target_page}" if target_page is not None else ""
            with st.expander("Original PDF Preview", expanded=True):
                components.html(
                    f'<iframe src="data:application/pdf;base64,{b64_pdf}{page_hash}" '
                    'width="100%" height="560" style="border:1px solid rgba(148,163,184,0.28);border-radius:8px;"></iframe>',
                    height=580,
                )
        else:
            with st.expander("Original Text File Preview", expanded=True):
                st.code(orig_bytes.decode("utf-8", errors="replace"), language=None)
    else:
        txt_download_name = Path(doc.file_name).stem + "_extracted.txt"
        st.download_button(
            "Download Full Extracted Text (.txt)",
            data=reconstructed_text.encode("utf-8"),
            file_name=txt_download_name,
            mime="text/plain; charset=utf-8",
            key="viewer_download_txt_btn",
        )
        st.info(
            "Displayed from your private indexed chunks with sequential line numbers (RLS-enforced). "
            "Original binary PDF/TXT files uploaded before this server session are not stored in PostgreSQL; "
            "re-uploading the file in this session enables inline original PDF preview and download."
        )

    line_counter = 1
    scrolled_anchor = False
    for ch in chunks:
        c_idx = int(ch["chunk_index"])
        p_num = ch.get("page_number")
        meta = ch.get("metadata") or {}
        pages = meta.get("page_numbers") if isinstance(meta, dict) else None
        if isinstance(pages, list) and len(pages) > 1:
            page_label = f"Pages {pages[0]}-{pages[-1]}"
        elif isinstance(pages, list) and len(pages) == 1:
            page_label = f"Page {pages[0]}"
        elif p_num is not None:
            page_label = f"Page {p_num}"
        else:
            page_label = "Text Document"

        lines = str(ch.get("content", "")).splitlines() or [""]
        start_line = line_counter
        end_line = line_counter + len(lines) - 1
        line_counter = end_line + 1

        is_target = (target_chunk is not None and c_idx == target_chunk) or (
            target_chunk is None and target_page is not None and p_num == target_page
        )
        anchor_attr = ' id="mka-target-chunk"' if (is_target and not scrolled_anchor) else ""
        if is_target and not scrolled_anchor:
            scrolled_anchor = True
        cls = "mka-viewer-chunk mka-viewer-chunk-target" if is_target else "mka-viewer-chunk"
        target_pill = ' &nbsp; <span class="mka-sim-pill">CITED SOURCE</span>' if is_target else ""
        line_html = "".join(
            f'<div class="mka-viewer-line">'
            f'<span class="mka-viewer-ln">L{start_line + offset}</span>'
            f'<span>{html.escape(line, quote=True) or "&nbsp;"}</span>'
            f"</div>"
            for offset, line in enumerate(lines)
        )
        st.markdown(
            f'<div{anchor_attr} class="{cls}">'
            f'<div class="mka-viewer-meta">{html.escape(page_label, quote=True)} • '
            f'Chunk {c_idx} • Lines L{start_line}–L{end_line}{target_pill}</div>'
            f"{line_html}</div>",
            unsafe_allow_html=True,
        )

    if scrolled_anchor:
        components.html(
            "<script>"
            "(function(){setTimeout(function(){try{"
            "var el=window.parent.document.getElementById('mka-target-chunk');"
            "if(el){el.scrollIntoView({behavior:'smooth',block:'center'});}"
            "}catch(e){}},200);})();"
            "</script>",
            height=0,
            width=0,
        )


def _render_sidebar(
    auth_service: AuthService,
    rag_service: RagService,
    session: AuthSession,
    documents: list[DocumentRecord] | None = None,
) -> None:
    """Render authenticated user info, workspace snapshot, sign-out, and model status."""
    role = session.profile.role if session.profile else "user"
    role_cls = "mka-role-pill mka-role-admin" if role == "admin" else "mka-role-pill"
    display_name = session.profile.full_name if session.profile and session.profile.full_name else session.email

    with st.sidebar:
        with st.container(border=True):
            safe_name = html.escape(display_name, quote=True)
            st.markdown(f"**{safe_name}** &nbsp; <span class=\"{role_cls}\">{role.upper()}</span>", unsafe_allow_html=True)
            st.caption(f"{session.email}")
            if documents is not None:
                c1, c2 = st.columns(2)
                c1.metric("Docs", len(documents))
                c2.metric("Chunks", sum(int(d.chunk_count or 0) for d in documents))
            if st.button("Sign Out", key="sign_out_btn", width="stretch"):
                auth_service.sign_out(session)
                _reset_user_session_data(clear_auth=True)
                st.rerun()

        if st.button("＋ New Chat", key="new_chat_btn", type="primary", width="stretch"):
            chat_store = get_chat_history_store()
            # Avoid stacking multiple empty "New Chat" threads.
            existing_active = st.session_state.get("active_chat_id")
            if isinstance(existing_active, str) and st.session_state.get("chat_messages"):
                new_id = chat_store.create_thread(session.user_id)
                st.session_state["active_chat_id"] = new_id
            elif not existing_active:
                new_id = chat_store.create_thread(session.user_id)
                st.session_state["active_chat_id"] = new_id
            st.session_state["chat_messages"] = []
            st.rerun()

        chat_store = get_chat_history_store()
        threads = chat_store.list_threads(session.user_id)
        active_chat_id = st.session_state.get("active_chat_id")
        if threads:
            st.markdown("### Chat History")
            for t in threads:
                tid = str(t["id"])
                is_active = tid == active_chat_id
                prefix = "● " if is_active else ""
                label = f"{prefix}{t['title']}"
                t_col, del_col = st.columns([5, 1])
                if t_col.button(label, key=f"select_chat_{tid}", width="stretch"):
                    st.session_state["active_chat_id"] = tid
                    st.session_state["chat_messages"] = chat_store.get_messages(session.user_id, tid) or []
                    st.rerun()
                if del_col.button("×", key=f"delete_chat_{tid}", help="Delete conversation"):
                    chat_store.delete_thread(session.user_id, tid)
                    if is_active:
                        st.session_state.pop("active_chat_id", None)
                        st.session_state.pop("chat_messages", None)
                        _ensure_active_chat_thread(session.user_id)
                    st.rerun()

        st.divider()
        st.markdown("### Retrieval Strategy")
        _mode_options = {
            "Vector RAG": "vector",
            "Graph RAG": "graph",
            "Hybrid GraphRAG": "hybrid",
        }
        _current_mode = str(st.session_state.get("retrieval_mode", "vector"))
        _default_idx = list(_mode_options.values()).index(_current_mode) if _current_mode in _mode_options.values() else 0
        _selected_label = st.radio(
            "Select retrieval mode",
            options=list(_mode_options.keys()),
            index=_default_idx,
            key="retrieval_mode_radio",
            label_visibility="collapsed",
        )
        st.session_state["retrieval_mode"] = _mode_options[_selected_label]

        st.divider()
        st.markdown("### System Status")
        raw_provider = getattr(rag_service.llm_service, "provider_name", "ollama")
        provider_label = (raw_provider if isinstance(raw_provider, str) and raw_provider.strip() else "ollama").capitalize()
        with st.container(border=True):
            st.caption(f"**LLM:** `{rag_service.llm_service.config.model_name}` ({provider_label})")
            st.caption("**Embeddings:** `all-MiniLM-L6-v2` (384-d CPU)")
            st.caption(
                f"**Retrieval:** Top-{rag_service.retrieval_service.config.default_top_k} | "
                f"Min {rag_service.retrieval_service.config.default_similarity_threshold:.2f}"
            )

        if st.button(f"Check {provider_label} Status", key="check_ollama_btn", width="stretch"):
            st.session_state["ollama_health"] = rag_service.llm_service.check_health()

        if st.button("Check Full System Health", key="check_full_health_btn", width="stretch"):
            st.session_state["system_health_report"] = collect_system_health(
                llm_service=rag_service.llm_service,
                embedding_service=rag_service.retrieval_service.embedding_service,
                graph_client=get_graph_client(),
                check_supabase_auth=True,
            )

        sys_report = st.session_state.get("system_health_report")
        if sys_report is not None:
            for comp in sys_report.components:
                icon = "✅" if comp.healthy else "⚠️"
                st.caption(f"{icon} `{comp.name}`: {comp.detail}")

        health: OllamaHealthStatus | None = st.session_state.get("ollama_health")
        if health is not None:
            if health.available and health.model_installed:
                st.success(f"{provider_label} ready (`{health.configured_model}`)")
            elif health.available:
                st.warning(health.error_message or f"Configured {provider_label} model is not available.")
            else:
                st.error(health.error_message or f"{provider_label} service is unavailable.")

        st.divider()
        if st.button("Clear Chat History", key="clear_chat_btn", width="stretch"):
            active_id = st.session_state.get("active_chat_id")
            if isinstance(active_id, str) and active_id:
                get_chat_history_store().clear_thread(session.user_id, active_id)
            st.session_state["chat_messages"] = []


def _render_graph_details(entities: list[str], paths: list[str], *, mode: str = "vector", fallback_used: bool = False) -> None:
    """Display compact entity and multi-hop relationship evidence under an answer."""
    if fallback_used:
        st.caption("ℹ️ Neo4j graph unavailable — automatically fell back to Vector RAG.")
    if not entities and not paths:
        return
    with st.expander(f"Knowledge Graph Evidence ({len(entities)} entities, {len(paths)} paths)", expanded=False):
        st.caption(f"Strategy used: `{mode}`")
        if entities:
            st.markdown("**Entities:** " + ", ".join(f"`{e}`" for e in entities[:15]))
        if paths:
            st.markdown("**Relationship Paths:**")
            for p_str in paths[:10]:
                st.markdown(f"- `{p_str}`")


def _build_graph_svg(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> str:
    """Render a lightweight, zero-dependency inline SVG graph for Streamlit Graph Explorer."""
    import math

    width, height = 760, 380
    cx, cy = width / 2, height / 2
    shown_nodes = nodes[:24]
    if not shown_nodes:
        return ""
    radius = min(width, height) * 0.36
    colors = {
        "PERSON": "#60A5FA",
        "ORGANIZATION": "#F59E0B",
        "TECHNOLOGY": "#34D399",
        "PRODUCT": "#A78BFA",
        "LOCATION": "#F472B6",
        "CONCEPT": "#38BDF8",
        "PROCESS": "#FB923C",
        "EVENT": "#F87171",
    }
    coords: dict[str, tuple[float, float]] = {}
    for idx, node in enumerate(shown_nodes):
        angle = (2 * math.pi * idx) / max(1, len(shown_nodes)) - math.pi / 2
        coords[str(node["id"])] = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))

    edge_svg: list[str] = []
    for edge in edges[:48]:
        src = coords.get(str(edge.get("source_id")))
        tgt = coords.get(str(edge.get("target_id")))
        if src is None or tgt is None:
            continue
        mx, my = (src[0] + tgt[0]) / 2, (src[1] + tgt[1]) / 2
        r_label = html.escape(str(edge.get("relationship_type", "")), quote=True)
        edge_svg.append(
            f'<line x1="{src[0]:.1f}" y1="{src[1]:.1f}" x2="{tgt[0]:.1f}" y2="{tgt[1]:.1f}" '
            'stroke="#64748B" stroke-width="1.4" stroke-opacity="0.7" />'
            f'<text x="{mx:.1f}" y="{my - 4:.1f}" fill="#94A3B8" font-size="9" text-anchor="middle">{r_label}</text>'
        )

    node_svg: list[str] = []
    for node in shown_nodes:
        nid = str(node["id"])
        x, y = coords[nid]
        ntype = str(node.get("type", "CONCEPT"))
        color = colors.get(ntype, "#818CF8")
        raw_label = str(node.get("label", ""))
        short_label = raw_label if len(raw_label) <= 18 else raw_label[:16] + "…"
        safe_label = html.escape(short_label, quote=True)
        safe_title = html.escape(f"{raw_label} ({ntype})", quote=True)
        node_svg.append(
            f'<g><title>{safe_title}</title>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="18" fill="{color}" fill-opacity="0.22" stroke="{color}" stroke-width="2" />'
            f'<text x="{x:.1f}" y="{y + 30:.1f}" fill="#E2E8F0" font-size="10" text-anchor="middle">{safe_label}</text>'
            "</g>"
        )

    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        'style="background:#0F172A;border:1px solid rgba(148,163,184,0.22);border-radius:10px;">'
        + "".join(edge_svg)
        + "".join(node_svg)
        + "</svg>"
    )


def _render_graph_explorer_tab(session: AuthSession) -> None:
    """Render user-scoped Neo4j knowledge graph explorer (never exposes Neo4j Browser)."""
    st.subheader("Knowledge Graph Explorer")
    st.caption(
        "Private tenant-scoped view of entities and relationships extracted from your own documents. "
        "Neo4j Browser remains bound strictly to localhost and is never exposed publicly."
    )

    graph_retrieval = get_graph_retrieval_service()
    if graph_retrieval is None:
        st.info(
            "Local Neo4j Community Edition is not configured or currently disabled. "
            "Start it locally with `docker compose -f docker-compose.neo4j.yml up -d` and set "
            "`NEO4J_PASSWORD` in your local `.env` to enable Graph Explorer. Vector RAG remains fully active."
        )
        return

    try:
        full_payload = graph_retrieval.get_explorer_payload(auth_session=session, limit=80)
    except Exception as exc:  # noqa: BLE001
        st.warning(
            f"Unable to reach local Neo4j ({type(exc).__name__}). "
            "Vector RAG remains fully available while Neo4j is offline."
        )
        return

    if not full_payload.documents and not full_payload.nodes:
        st.info("No graph entities indexed for your account yet. Upload a document with Neo4j running to build your knowledge graph.")
        return

    f1, f2 = st.columns(2)
    doc_choices = {"All Documents": None}
    for doc in full_payload.documents:
        doc_choices[f"{doc['file_name']} ({doc['chunk_count']} chunks)"] = doc["document_id"]
    selected_doc_label = f1.selectbox("Filter by Document", options=list(doc_choices.keys()), key="gx_doc_filter")
    type_choices = ["All Types"] + list(full_payload.entity_types)
    selected_type_label = f2.selectbox("Filter by Entity Type", options=type_choices, key="gx_type_filter")

    selected_doc_id = doc_choices[selected_doc_label]
    selected_entity_type = None if selected_type_label == "All Types" else selected_type_label

    if selected_doc_id is not None or selected_entity_type is not None:
        try:
            payload = graph_retrieval.get_explorer_payload(
                auth_session=session,
                document_id=selected_doc_id,
                entity_type=selected_entity_type,
                limit=80,
            )
        except Exception as exc:  # noqa: BLE001
            st.warning(f"Graph filter query failed ({type(exc).__name__}).")
            return
    else:
        payload = full_payload

    k1, k2, k3 = st.columns(3)
    k1.metric("Documents", len(full_payload.documents))
    k2.metric("Entities Shown", len(payload.nodes))
    k3.metric("Relationships Shown", len(payload.edges))

    svg_html = _build_graph_svg(payload.nodes, payload.edges)
    if svg_html:
        st.markdown(svg_html, unsafe_allow_html=True)
        if len(payload.nodes) > 24:
            st.caption(f"Showing first 24 of {len(payload.nodes)} entities in the visual diagram. Full list below.")

    if payload.nodes:
        st.markdown("**Entities**")
        st.dataframe(
            [
                {
                    "Entity": n["label"],
                    "Type": n["type"],
                    "Documents": ", ".join(n.get("source_files") or []),
                    "References": ", ".join(n.get("source_refs") or []),
                }
                for n in payload.nodes
            ],
            width="stretch",
            hide_index=True,
        )

    if payload.edges:
        st.markdown("**Relationships**")
        st.dataframe(
            [
                {
                    "Source": e["source_name"],
                    "Relationship": e["relationship_type"],
                    "Target": e["target_name"],
                    "Confidence": f"{e['confidence']:.2f}",
                    "Source Reference": e.get("source_reference") or e.get("file_name", ""),
                }
                for e in payload.edges
            ],
            width="stretch",
            hide_index=True,
        )


def _queue_quick_prompt(prompt_text: str) -> None:
    """Persist a clicked quick-prompt across Streamlit reruns so it never gets dropped."""
    st.session_state["pending_quick_prompt"] = prompt_text


def _render_chat_tab(
    rag_service: RagService,
    session: AuthSession,
    has_documents: bool,
    pending_query: str | None = None,
) -> None:
    """Render the user-isolated grounded RAG Q&A chat history and handle submitted queries."""
    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = []

    messages: list[dict[str, Any]] = st.session_state["chat_messages"]

    # Pick up any quick prompt queued by an on_click callback before deciding what to show.
    queued_prompt = st.session_state.pop("pending_quick_prompt", None)
    if pending_query is None and isinstance(queued_prompt, str) and queued_prompt.strip():
        pending_query = queued_prompt.strip()

    if not has_documents:
        st.info(
            "No ingested documents detected in your account yet. Upload a PDF or TXT document in the "
            "**Upload & Manage Documents** tab first, then ask questions here."
        )
    elif not messages and pending_query is None:
        st.info(
            "Ask a question about your uploaded documents below. Answers are grounded strictly "
            "in your retrieved chunks with verified inline source citations."
        )
        st.caption("Quick prompts:")
        q_cols = st.columns(3)
        suggestions = [
            "What are the remote work and meal reimbursement policies?",
            "How does Orion Search Engine handle vector indexing?",
            "What policies or rules are mentioned in my documents?",
        ]
        for idx, (col, prompt_text) in enumerate(zip(q_cols, suggestions)):
            col.button(
                prompt_text,
                key=f"quick_prompt_{idx}",
                width="stretch",
                on_click=_queue_quick_prompt,
                args=(prompt_text,),
            )

    for msg in messages:
        with st.chat_message(msg["role"]):
            if msg["role"] == "assistant" and msg.get("status") == "error":
                st.error(msg["content"])
            else:
                st.markdown(msg["content"])

            if msg["role"] == "assistant":
                _render_citations(msg.get("citations", []))
                _render_graph_details(
                    msg.get("graph_entities", []),
                    msg.get("graph_paths", []),
                    mode=str(msg.get("retrieval_mode", "vector")),
                    fallback_used=bool(msg.get("fallback_used", False)),
                )
                if msg.get("metrics"):
                    st.caption(msg["metrics"])

    if pending_query is None:
        return

    cleaned_query = pending_query.strip()
    if not cleaned_query:
        st.warning("Please enter a non-empty question.")
        return

    messages.append({"role": "user", "content": cleaned_query})
    active_chat_id = _ensure_active_chat_thread(session.user_id)
    get_chat_history_store().save_messages(session.user_id, active_chat_id, messages)
    with st.chat_message("user"):
        st.markdown(cleaned_query)

    selected_mode = str(st.session_state.get("retrieval_mode", "vector"))
    with st.chat_message("assistant"):
        with st.spinner("Retrieving relevant context and generating grounded answer..."):
            if selected_mode == "vector":
                response: RagResponse = rag_service.answer_question(
                    cleaned_query,
                    auth_session=session,
                    verify_remote=False,
                )
            else:
                response = rag_service.answer_question(
                    cleaned_query,
                    auth_session=session,
                    verify_remote=False,
                    retrieval_mode=selected_mode,
                )

        if response.status == "error":
            lowered_err = response.answer.lower()
            raw_err = (response.error_message or "").lower()
            combined_err = f"{lowered_err} {raw_err}"
            if any(
                marker in combined_err
                for marker in (
                    "account has been disabled",
                    "unauthorized: active authenticated user required",
                    "session has expired",
                    "invalid or expired",
                    "please sign in",
                )
            ):
                _reset_user_session_data(clear_auth=True)
                st.session_state["auth_notice"] = response.answer
                st.rerun()
            st.error(response.answer)
        else:
            st.markdown(response.answer)

        serialized_citations = [
            {
                "citation_id": c.citation_id,
                "label": c.format_label(),
                "similarity": c.similarity,
                "excerpt": c.excerpt,
                "document_id": c.document_id,
                "chunk_index": c.chunk_index,
                "page_number": c.page_number,
            }
            for c in response.citations
        ]
        _render_citations(serialized_citations)
        r_mode = str(getattr(response, "retrieval_mode", selected_mode))
        r_entities = list(getattr(response, "graph_entities", []) or [])
        r_paths = list(getattr(response, "graph_paths", []) or [])
        r_fallback = bool(getattr(response, "fallback_used", False))
        _render_graph_details(r_entities, r_paths, mode=r_mode, fallback_used=r_fallback)

        metrics_text = (
            f"Strategy: `{r_mode}` | "
            f"Retrieval: `{response.retrieval_latency_ms:.0f} ms` | "
            f"LLM: `{response.llm_latency_ms:.0f} ms` | "
            f"Total: `{response.total_latency_ms:.0f} ms` | "
            f"Model: `{response.model_name}`"
        )
        st.caption(metrics_text)

    messages.append(
        {
            "role": "assistant",
            "content": response.answer,
            "status": response.status,
            "citations": serialized_citations,
            "metrics": metrics_text,
            "retrieval_mode": r_mode,
            "graph_entities": r_entities,
            "graph_paths": r_paths,
            "fallback_used": r_fallback,
        }
    )
    get_chat_history_store().save_messages(session.user_id, active_chat_id, messages)


def _render_upload_tab(
    ingestion_service: IngestionService,
    session: AuthSession,
) -> list[DocumentRecord]:
    """Render single/multi-file document upload, batch summary, and user document list."""
    max_mb = ingestion_service.max_file_size_bytes / (1024 * 1024)

    uploader_nonce = int(st.session_state.get("uploader_nonce", 0) or 0)
    uploaded_files = st.file_uploader(
        "Upload one or more documents (PDF or TXT)",
        type=["pdf", "txt"],
        accept_multiple_files=True,
        key=f"doc_uploader_{uploader_nonce}",
        help=f"Maximum {MAX_FILES_PER_BATCH} files per batch, up to {max_mb:.0f} MB per file.",
    )

    if uploaded_files:
        too_many = len(uploaded_files) > MAX_FILES_PER_BATCH
        if too_many:
            st.warning(
                f"Selected {len(uploaded_files)} files. Only the first {MAX_FILES_PER_BATCH} "
                "files will be processed in this batch."
            )
            selected_files = uploaded_files[:MAX_FILES_PER_BATCH]
        else:
            selected_files = list(uploaded_files)

        preview_rows: list[dict[str, Any]] = []
        valid_entries: list[tuple[Any, str, int]] = []
        oversized_count = 0
        for uf in selected_files:
            reported_size = int(getattr(uf, "size", 0) or 0)
            try:
                display_name = sanitize_filename(uf.name)
            except Exception:  # noqa: BLE001
                display_name = "uploaded_document"
            ext = Path(display_name).suffix.lstrip(".").upper() or "UNKNOWN"
            is_oversized = reported_size > ingestion_service.max_file_size_bytes
            if is_oversized:
                oversized_count += 1
            else:
                valid_entries.append((uf, display_name, reported_size))
            preview_rows.append(
                {
                    "File Name": display_name,
                    "Type": ext,
                    "Size": _format_file_size(reported_size),
                    "Check": f"Exceeds {max_mb:.1f} MB limit" if is_oversized else "Ready",
                }
            )

        with st.container(border=True):
            st.markdown(f"**Selected Files ({len(selected_files)})**")
            st.dataframe(preview_rows, width="stretch", hide_index=True)

        if oversized_count:
            st.error(
                f"{oversized_count} file(s) exceed the maximum allowed size of {max_mb:.1f} MB "
                "and will be skipped."
            )

        allow_duplicate = st.checkbox(
            "Allow re-ingestion if a file already exists",
            value=False,
        )

        btn_label = (
            "Upload and Process Document"
            if len(valid_entries) == 1
            else f"Upload and Process {len(valid_entries)} Documents"
        )
        if st.button(btn_label, type="primary", disabled=len(valid_entries) == 0, key="upload_process_btn"):
            sig_map: dict[str, IngestionResult] = st.session_state.setdefault("last_upload_signatures", {})
            batch_results: list[IngestionResult] = []
            skipped_in_session = 0
            progress = st.progress(0.0, text="Preparing upload batch...")
            total = len(valid_entries)

            for idx, (uf, display_name, _reported_size) in enumerate(valid_entries, start=1):
                progress.progress((idx - 1) / total, text=f"Processing {idx}/{total}: {display_name}...")
                raw_bytes = uf.getvalue()
                file_hash = hashlib.sha256(raw_bytes).hexdigest()
                upload_signature = f"{session.user_id}:{display_name}:{len(raw_bytes)}:{file_hash}"
                prev_res = sig_map.get(upload_signature)
                already_processed = (
                    prev_res is not None
                    and prev_res.status == "completed"
                    and not allow_duplicate
                )

                if already_processed:
                    skipped_in_session += 1
                    continue

                try:
                    result = ingestion_service.ingest_document(
                        uf.name,
                        raw_bytes,
                        auth_session=session,
                        allow_duplicate=allow_duplicate,
                        verify_remote=False,
                    )
                except (AuthenticationError, AuthorizationError, AccountDisabledError) as exc:
                    progress.empty()
                    if isinstance(exc, (SessionExpiredError, AccountDisabledError, AuthenticationError)):
                        _reset_user_session_data(clear_auth=True)
                        st.session_state["auth_notice"] = str(exc)
                        st.rerun()
                    st.error(str(exc))
                    return []

                sig_map[upload_signature] = result
                if result.status == "completed" and result.document_id and not result.is_duplicate:
                    get_original_document_store().put(
                        session.user_id,
                        result.document_id,
                        result.file_name,
                        result.file_type,
                        raw_bytes,
                    )
                st.session_state["last_upload_signature"] = upload_signature
                st.session_state["last_ingestion_result"] = result
                batch_results.append(result)

            progress.progress(1.0, text=f"Completed batch ({len(batch_results)} processed).")
            progress.empty()

            if skipped_in_session:
                st.session_state["doc_action_notice"] = (
                    f"Skipped {skipped_in_session} file(s) already processed in this session. "
                    "Enable 'Allow re-ingestion' to process them again."
                )

            if batch_results:
                st.session_state["last_batch_results"] = batch_results
                _load_documents_cached(ingestion_service, session, force_refresh=True)
            else:
                st.session_state.pop("last_batch_results", None)

            # Rotate uploader widget key so processed files are cleared automatically from the dropzone.
            st.session_state["uploader_nonce"] = uploader_nonce + 1
            st.rerun()

    batch_results = st.session_state.get("last_batch_results")
    if isinstance(batch_results, list) and len(batch_results) > 1:
        ok_count = sum(1 for r in batch_results if r.status == "completed" and not r.is_duplicate)
        dup_count = sum(1 for r in batch_results if r.status == "completed" and r.is_duplicate)
        fail_count = sum(1 for r in batch_results if r.status != "completed")
        st.subheader("Batch Upload Summary")
        b1, b2, b3 = st.columns(3)
        b1.metric("Ingested", ok_count)
        b2.metric("Duplicates Skipped", dup_count)
        b3.metric("Failed", fail_count)
        for res in batch_results:
            badge = "⚠️ Duplicate" if res.is_duplicate else ("✅ Completed" if res.status == "completed" else "❌ Failed")
            with st.expander(f"{badge} — {res.file_name} ({res.chunk_count} chunks)", expanded=(res.status != "completed")):
                _render_ingestion_summary(res)
    else:
        last_result: IngestionResult | None = st.session_state.get("last_ingestion_result")
        if last_result is not None:
            _render_ingestion_summary(last_result)

    st.divider()
    return _render_ingested_documents(ingestion_service, session)


def _render_admin_tab(auth_service: AuthService, session: AuthSession) -> None:
    """Render admin-only user management view (no access to other users' documents)."""
    st.subheader("User Management (Admin)")
    st.caption(
        "Administrators can view user status and disable/reactivate accounts. "
        "Private document contents of other users are not exposed here."
    )

    try:
        users: list[UserProfile] = auth_service.admin_list_users(session)
    except (AuthenticationError, AuthorizationError, AccountDisabledError, ConfigurationError) as exc:
        if isinstance(exc, (SessionExpiredError, AccountDisabledError, AuthenticationError)):
            _reset_user_session_data(clear_auth=True)
            st.session_state["auth_notice"] = str(exc)
            st.rerun()
        st.error(str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("Unexpected admin user list error (%s).", type(exc).__name__)
        st.error("Unable to load user directory due to an unexpected internal error.")
        return

    rows = [
        {
            "Email": u.email,
            "Full Name": u.full_name or "-",
            "Role": u.role,
            "Active": u.is_active,
            "Created": u.created_at.strftime("%Y-%m-%d %H:%M UTC"),
            "User ID": u.id,
        }
        for u in users
    ]
    st.dataframe(rows, width="stretch", hide_index=True)

    other_users = [u for u in users if u.id != session.user_id]
    if not other_users:
        st.info("No other user accounts exist yet.")
        return

    options = {
        f"{u.email} ({'Active' if u.is_active else 'Disabled'}, role={u.role})": u
        for u in other_users
    }
    selected_label = st.selectbox(
        "Select user to enable or disable",
        options=list(options.keys()),
        key="admin_user_select",
    )
    target = options[selected_label]
    action_label = "Disable Account" if target.is_active else "Reactivate Account"
    if st.button(action_label, key="admin_toggle_active_btn"):
        try:
            updated = auth_service.admin_set_user_active(
                session,
                target.id,
                not target.is_active,
            )
        except (AuthenticationError, AuthorizationError, AccountDisabledError) as exc:
            if isinstance(exc, (SessionExpiredError, AccountDisabledError, AuthenticationError)):
                _reset_user_session_data(clear_auth=True)
                st.session_state["auth_notice"] = str(exc)
                st.rerun()
            st.error(str(exc))
        except ValueError as exc:
            st.error(str(exc))
        else:
            status_word = "reactivated" if updated.is_active else "disabled"
            st.success(f"Account `{updated.email}` {status_word}.")
            st.rerun()


def _reconcile_auth_session(
    auth_service: AuthService,
    cookie_controller: Any | None,
) -> tuple[AuthSession | None, str]:
    """Centralized Supabase Auth session restoration, cross-tab sync, and refresh.

    Handles browser refresh (`F5`), opening new tabs, simultaneous tab refreshes
    (serialized per opaque handle), cross-tab sign-out invalidation, and transient
    network errors (never logging users out on temporary network blips).

    Returns `(active_session_or_none, event_name)`.
    """
    store = get_opaque_session_store()
    raw_session: AuthSession | None = st.session_state.get("auth_session")
    existing_sid = st.session_state.get("opaque_session_id")
    restored_from_cookie = False
    adopted_rotated_token = False

    # 1. Cross-tab sign-out & token-rotation sync for already-loaded tabs.
    if raw_session is not None and isinstance(existing_sid, str) and existing_sid:
        shared_session = store.get(existing_sid)
        if shared_session is None:
            # Another tab signed out (or session expired in store) -> sync logout here immediately.
            _reset_user_session_data(clear_auth=True)
            _emit_pending_cookie_action(cookie_controller)
            st.session_state["auth_notice"] = "You have been signed out."
            st.session_state["auth_event"] = "SIGNED_OUT"
            return None, "SIGNED_OUT"
        if shared_session.access_token != raw_session.access_token:
            # Another tab rotated the Supabase token pair -> adopt the latest tokens.
            raw_session = shared_session
            st.session_state["auth_session"] = shared_session
            adopted_rotated_token = True

    # 2. Initial load / F5 refresh / new tab -> restore via HTTP cookie or CookieController.
    if raw_session is None:
        cookie_sid = _read_session_cookie(cookie_controller)
        if cookie_sid:
            stored_session = store.get(cookie_sid)
            if stored_session is not None:
                raw_session = stored_session
                st.session_state["opaque_session_id"] = cookie_sid
                existing_sid = cookie_sid
                restored_from_cookie = True
                st.session_state["_cookie_hydration_pending"] = False
            else:
                st.session_state["pending_cookie_action"] = ("clear", "")
                _emit_pending_cookie_action(cookie_controller)
                st.session_state["auth_event"] = "SESSION_INVALID"
                return None, "SESSION_INVALID"
        elif cookie_controller is not None:
            # Wait up to one rerun for CookieController's React iframe to deliver cookies.
            try:
                raw_all = cookie_controller.getAll()
            except Exception:  # noqa: BLE001
                raw_all = {}
            hydrated_once = bool(st.session_state.get("_cookie_hydration_checked"))
            # Only pause on a real empty dict (not a MagicMock in offline unit tests).
            if isinstance(raw_all, dict) and not raw_all and not hydrated_once:
                st.session_state["_cookie_hydration_checked"] = True
                # Give real browser iframe one tick to post back cookies on F5/new tab.
                time.sleep(0.25)
                st.rerun()

    if raw_session is None:
        st.session_state["auth_event"] = "INITIAL_SESSION"
        return None, "INITIAL_SESSION"

    # 3. Validate/refresh with Supabase Auth (serialized per handle to avoid multi-tab races).
    verify_remote = True if restored_from_cookie else _should_verify_session_remotely(raw_session)
    lock_sid = existing_sid if isinstance(existing_sid, str) and existing_sid else None
    lock = store.get_refresh_lock(lock_sid) if lock_sid else None

    try:
        if lock is not None and (verify_remote or raw_session.is_expired()):
            with lock:
                latest = store.get(lock_sid)
                if latest is not None and latest.access_token != raw_session.access_token and not latest.is_expired():
                    active_session = latest
                    event = "TOKEN_REFRESHED"
                else:
                    candidate = latest if latest is not None else raw_session
                    was_expired = candidate.is_expired()
                    active_session = auth_service.validate_session(candidate, verify_remote=verify_remote)
                    if lock_sid:
                        store.put(lock_sid, active_session)
                    event = (
                        "TOKEN_REFRESHED"
                        if (adopted_rotated_token or was_expired or active_session.access_token != candidate.access_token)
                        else "INITIAL_SESSION"
                    )
        else:
            was_expired = raw_session.is_expired()
            active_session = auth_service.validate_session(raw_session, verify_remote=verify_remote)
            if lock_sid:
                store.put(lock_sid, active_session)
            event = (
                "TOKEN_REFRESHED"
                if (adopted_rotated_token or was_expired or active_session.access_token != raw_session.access_token)
                else "INITIAL_SESSION"
            )

        st.session_state["auth_session"] = active_session
        st.session_state["auth_event"] = event
        if verify_remote:
            _mark_session_remotely_verified(active_session)
        return active_session, event
    except (SessionExpiredError, AccountDisabledError) as exc:
        _reset_user_session_data(clear_auth=True)
        _emit_pending_cookie_action(cookie_controller)
        st.session_state["auth_notice"] = str(exc)
        st.session_state["auth_event"] = "SESSION_INVALID"
        return None, "SESSION_INVALID"
    except AuthenticationError as exc:
        # Preserve Supabase session during transient network failures instead of forced logout.
        if getattr(exc, "retryable", False) and not raw_session.is_expired():
            logger.warning("Transient auth network error; preserving session (%s).", type(exc).__name__)
            st.warning("Temporary connection issue verifying your session. Your login was preserved—please retry shortly.")
            st.session_state["auth_event"] = "NETWORK_ERROR"
            return raw_session, "NETWORK_ERROR"
        _reset_user_session_data(clear_auth=True)
        _emit_pending_cookie_action(cookie_controller)
        st.session_state["auth_notice"] = str(exc)
        st.session_state["auth_event"] = "SESSION_INVALID"
        return None, "SESSION_INVALID"


def main() -> None:
    """Render the Mini Knowledge AI Multi-User RAG Assistant."""
    st.set_page_config(
        page_title="Mini Knowledge AI – RAG Assistant",
        page_icon="📚",
        layout="centered",
    )
    _load_streamlit_secrets_into_env()
    _inject_custom_styles()
    cookie_controller = _get_cookie_controller()
    _emit_pending_cookie_action(cookie_controller)

    st.title("Mini Knowledge AI – RAG Assistant")
    st.markdown(
        "Private multi-user knowledge assistant powered by Supabase Auth + RLS, "
        "`all-MiniLM-L6-v2` CPU embeddings, `pgvector`, and configurable LLM inference."
    )

    auth_service = get_auth_service()
    active_session, _auth_event = _reconcile_auth_session(auth_service, cookie_controller)
    if active_session is None:
        _render_hero_badges()
        _render_auth_screen(auth_service)
        return

    _ensure_session_isolation(active_session)
    _ensure_active_chat_thread(active_session.user_id)

    try:
        ingestion_service = get_ingestion_service()
    except ConfigurationError as exc:
        st.error(f"Application resource configuration error: {exc}")
        return
    rag_service = get_rag_service()
    raw_provider = getattr(rag_service.llm_service, "provider_name", "ollama")
    provider_label = (raw_provider if isinstance(raw_provider, str) and raw_provider.strip() else "ollama").capitalize()
    _render_hero_badges(provider_label)

    documents, _ = _load_documents_cached(
        ingestion_service,
        active_session,
        force_refresh=False,
    )

    _render_sidebar(auth_service, rag_service, active_session, documents=documents)

    # Authenticated, RLS-enforced Source Document Viewer opened in a new tab from citations.
    viewer_doc_id = st.query_params.get("doc")
    if isinstance(viewer_doc_id, str) and viewer_doc_id.strip():
        _render_source_viewer(
            ingestion_service,
            active_session,
            viewer_doc_id,
            raw_chunk=st.query_params.get("chunk"),
            raw_page=st.query_params.get("page"),
        )
        return

    is_admin = (
        active_session.profile is not None
        and active_session.profile.role == "admin"
        and active_session.profile.is_active
    )

    # Render chat input outside st.tabs so Streamlit pins it cleanly at the bottom of the screen.
    submitted_query = st.chat_input("Ask a question about your uploaded documents...")

    if is_admin:
        chat_tab, upload_tab, graph_tab, admin_tab = st.tabs(
            ["Ask Questions", "Upload & Manage Documents", "Graph Explorer", "Admin Panel"]
        )
        with admin_tab:
            _render_admin_tab(auth_service, active_session)
    else:
        chat_tab, upload_tab, graph_tab = st.tabs(
            ["Ask Questions", "Upload & Manage Documents", "Graph Explorer"]
        )

    with upload_tab:
        documents = _render_upload_tab(ingestion_service, active_session)

    with graph_tab:
        _render_graph_explorer_tab(active_session)

    with chat_tab:
        _render_chat_tab(
            rag_service,
            active_session,
            has_documents=len(documents) > 0,
            pending_query=submitted_query,
        )


if __name__ == "__main__":
    main()
