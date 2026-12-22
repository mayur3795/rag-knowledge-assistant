"""Lightweight, privacy-safe structured logging, operational metrics, and health checks."""

from __future__ import annotations

import logging
import os
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import load_supabase_auth_config
from src.services.embedding_service import DEFAULT_EMBEDDING_MODEL, DEFAULT_MODEL_CACHE_DIR

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]*)?")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"((?:password|passwd|secret|api_?key|anon_?key|service_?role|access_?token|refresh_?token|authorization)\s*[=:]\s*)([^\s,;'\"]+)",
    re.IGNORECASE,
)
_CTRL_LOG_RE = re.compile(r"[\r\n\x00-\x1f\x7f]+")


def sanitize_log_value(value: Any, *, max_len: int = 80) -> str:
    """Strip newlines/control chars and redact secret patterns from log values."""
    text = str(value) if value is not None else ""
    cleaned = _CTRL_LOG_RE.sub(" ", text).strip()
    cleaned = redact_sensitive_text(cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def redact_sensitive_text(text: str) -> str:
    """Scrub JWTs, Bearer tokens, and secret key-value patterns from text."""
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", text)
    redacted = _JWT_RE.sub("[REDACTED_JWT]", redacted)
    redacted = _SECRET_KV_RE.sub(r"\1[REDACTED]", redacted)
    return redacted


class SensitiveDataFilter(logging.Filter):
    """Logging filter that guarantees secrets and forged newlines never reach log sinks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:  # noqa: BLE001
            rendered = str(record.msg)
        safe_msg = redact_sensitive_text(_CTRL_LOG_RE.sub(" ", rendered))
        record.msg = safe_msg
        record.args = ()
        return True


class StructuredLogFormatter(logging.Formatter):
    """Consistent UTC timestamp + level + component + correlation/operation formatter."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        base = f"{ts} | {record.levelname:<7} | {record.name} | {record.getMessage()}"
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            safe_exc = redact_sensitive_text(record.exc_text)
            return f"{base}\n{safe_exc}"
        return base


_CONFIGURED_FLAG = "_mini_rag_logging_configured"


def configure_logging(level: str | None = None, *, force: bool = False) -> logging.Logger:
    """Configure root logger idempotently with StructuredLogFormatter and SensitiveDataFilter."""
    root = logging.getLogger()
    resolved_name = (level or os.getenv("LOG_LEVEL", "INFO")).strip().upper()
    numeric_level = getattr(logging, resolved_name, logging.INFO)

    if getattr(root, _CONFIGURED_FLAG, False) and not force:
        root.setLevel(numeric_level)
        return root

    if force:
        for h in list(root.handlers):
            if getattr(h, "_mini_rag_handler", False):
                root.removeHandler(h)

    has_ours = any(getattr(h, "_mini_rag_handler", False) for h in root.handlers)
    if not has_ours:
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredLogFormatter())
        handler.addFilter(SensitiveDataFilter())
        setattr(handler, "_mini_rag_handler", True)
        root.addHandler(handler)

    root.setLevel(numeric_level)
    setattr(root, _CONFIGURED_FLAG, True)
    return root


class OperationalMetrics:
    """Thread-safe in-process counters and recent stage latency tracker."""

    def __init__(self, *, max_samples: int = 200) -> None:
        self._lock = threading.Lock()
        self._max_samples = max_samples
        self._counters: dict[str, int] = {
            "uploads_total": 0,
            "uploads_failed": 0,
            "uploads_duplicate": 0,
            "retrievals_total": 0,
            "rag_requests_total": 0,
            "no_context_total": 0,
            "errors_total": 0,
            "timeouts_total": 0,
            "auth_failures_total": 0,
            "authz_failures_total": 0,
        }
        self._timings_ms: dict[str, deque[float]] = {
            "extraction": deque(maxlen=max_samples),
            "chunking": deque(maxlen=max_samples),
            "embedding": deque(maxlen=max_samples),
            "persistence": deque(maxlen=max_samples),
            "upload_total": deque(maxlen=max_samples),
            "retrieval": deque(maxlen=max_samples),
            "llm_generation": deque(maxlen=max_samples),
            "rag_total": deque(maxlen=max_samples),
        }

    def increment(self, name: str, value: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + value

    def record_timing(self, stage: str, duration_ms: float) -> None:
        with self._lock:
            buf = self._timings_ms.get(stage)
            if buf is None:
                buf = deque(maxlen=self._max_samples)
                self._timings_ms[stage] = buf
            buf.append(round(float(duration_ms), 2))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = dict(self._counters)
            timings: dict[str, dict[str, float | int]] = {}
            for stage, buf in self._timings_ms.items():
                if buf:
                    timings[stage] = {
                        "count": len(buf),
                        "last_ms": buf[-1],
                        "avg_ms": round(sum(buf) / len(buf), 2),
                    }
                else:
                    timings[stage] = {"count": 0, "last_ms": 0.0, "avg_ms": 0.0}
            return {"counters": counters, "timings_ms": timings}

    def reset(self) -> None:
        with self._lock:
            for k in self._counters:
                self._counters[k] = 0
            for buf in self._timings_ms.values():
                buf.clear()


METRICS = OperationalMetrics()


@dataclass(frozen=True)
class ComponentHealth:
    """Health summary for a single local or remote dependency."""

    name: str
    healthy: bool
    detail: str


@dataclass(frozen=True)
class SystemHealthReport:
    """Aggregated non-sensitive runtime health status across core components."""

    overall_healthy: bool
    checked_at_utc: str
    components: list[ComponentHealth] = field(default_factory=list)


def collect_system_health(
    *,
    llm_service: Any | None = None,
    embedding_service: Any | None = None,
    graph_client: Any | None = None,
    check_supabase_auth: bool = True,
    check_db_tcp: bool = False,
) -> SystemHealthReport:
    """Probe Streamlit runtime, embedding cache, Supabase Auth/DB, and local Ollama health."""
    import requests

    components: list[ComponentHealth] = []

    # 1. Streamlit runtime availability
    try:
        import streamlit as st_mod

        components.append(
            ComponentHealth("streamlit", True, f"Streamlit {getattr(st_mod, '__version__', 'ok')} loaded")
        )
    except Exception as exc:  # noqa: BLE001
        components.append(ComponentHealth("streamlit", False, f"Unavailable ({type(exc).__name__})"))

    # 2. Embedding model availability (inspect loaded state or local cache without blocking cold load)
    cache_dir = DEFAULT_MODEL_CACHE_DIR
    model_name = DEFAULT_EMBEDDING_MODEL
    is_loaded = False
    if embedding_service is not None:
        cfg = getattr(embedding_service, "config", None)
        if cfg is not None:
            cache_dir = Path(cfg.cache_dir)
            model_name = cfg.model_name
        is_loaded = getattr(embedding_service, "_model", None) is not None
    cache_exists = cache_dir.exists() and any(cache_dir.iterdir())
    emb_ok = is_loaded or cache_exists
    emb_detail = (
        f"Loaded in memory ({model_name})"
        if is_loaded
        else (f"Cached locally ({model_name})" if cache_exists else f"Not yet cached ({model_name})")
    )
    components.append(ComponentHealth("embeddings", emb_ok, emb_detail))

    # 3. Supabase Auth / PostgREST reachability (public health endpoint, no secrets exposed)
    if check_supabase_auth:
        try:
            auth_cfg = load_supabase_auth_config(load_env=False)
            resp = requests.get(
                f"{auth_cfg.supabase_url}/auth/v1/settings",
                headers={"apikey": auth_cfg.anon_key},
                timeout=min(5.0, auth_cfg.timeout_seconds),
            )
            auth_ok = resp.status_code == 200
            components.append(
                ComponentHealth(
                    "supabase_auth",
                    auth_ok,
                    f"HTTP {resp.status_code}" if auth_ok else f"Unexpected HTTP {resp.status_code}",
                )
            )
        except Exception as exc:  # noqa: BLE001
            components.append(
                ComponentHealth("supabase_auth", False, f"Unavailable ({type(exc).__name__})")
            )

    # 4. Optional direct PostgreSQL connectivity check
    if check_db_tcp:
        try:
            from src.database import db_connection

            with db_connection(connect_timeout=5) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1;")
                    cur.fetchone()
            components.append(ComponentHealth("supabase_db", True, "PostgreSQL SELECT 1 OK"))
        except Exception as exc:  # noqa: BLE001
            components.append(
                ComponentHealth("supabase_db", False, f"Unavailable ({type(exc).__name__})")
            )

    # 5. Configured LLM provider check (Ollama default, optional Groq/Gemini cloud demo)
    if llm_service is not None:
        raw_provider = getattr(llm_service, "provider_name", "ollama")
        provider_name = raw_provider if isinstance(raw_provider, str) and raw_provider.strip() else "ollama"
        health = llm_service.check_health()
        if health.available and health.model_installed:
            components.append(ComponentHealth(provider_name, True, f"Ready ({health.configured_model})"))
        elif health.available:
            components.append(
                ComponentHealth(provider_name, False, f"Model missing ({health.configured_model})")
            )
        else:
            components.append(ComponentHealth(provider_name, False, "Service unavailable"))

    # 6. Optional Neo4j Community Edition knowledge graph health check
    if graph_client is not None:
        try:
            from src.graph.graph_health import check_graph_health

            g_health = check_graph_health(graph_client)
            components.append(ComponentHealth("neo4j_graph", g_health.available, g_health.detail))
        except Exception as exc:  # noqa: BLE001
            components.append(
                ComponentHealth("neo4j_graph", False, f"Unavailable ({type(exc).__name__})")
            )

    overall = all(c.healthy for c in components)
    return SystemHealthReport(
        overall_healthy=overall,
        checked_at_utc=datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        components=components,
    )
