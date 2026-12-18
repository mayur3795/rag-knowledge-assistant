"""Server-side PostgreSQL connection utilities for Supabase."""

from __future__ import annotations

import atexit
import logging
import os
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import psycopg

from src.config import SupabaseConfig, load_supabase_config
from src.exceptions import (
    DatabaseConnectionError,
    DatabaseTimeoutError,
    generate_correlation_id,
)

logger = logging.getLogger(__name__)
DEFAULT_DB_CONNECT_TIMEOUT_SECONDS = 10


def get_db_connect_timeout() -> int:
    """Read configurable PostgreSQL TCP connect timeout in seconds (default 10s)."""
    raw = os.getenv("SUPABASE_DB_CONNECT_TIMEOUT", "").strip()
    if raw:
        try:
            val = int(raw)
            if 1 <= val <= 60:
                return val
        except ValueError:
            pass
    return DEFAULT_DB_CONNECT_TIMEOUT_SECONDS


_POOL_LOCK = threading.Lock()
_SHARED_CONN: psycopg.Connection | None = None
_SHARED_LAST_USED: float = 0.0
_HEALTH_CHECK_INTERVAL_SECONDS = 30.0
_REGISTERED_PGVECTOR_CONNS: weakref.WeakSet[object] = weakref.WeakSet()


def ensure_pgvector_registered(
    conn: psycopg.Connection,
    register_fn: Callable[[psycopg.Connection], None],
) -> None:
    """Register pgvector adapters at most once per connection to avoid repeated catalog queries."""
    if conn in _REGISTERED_PGVECTOR_CONNS:
        return
    register_fn(conn)
    _REGISTERED_PGVECTOR_CONNS.add(conn)


def get_db_connection(
    config: SupabaseConfig | None = None,
    *,
    connect_timeout: int | None = None,
) -> psycopg.Connection:
    """Open and return a new SSL-protected PostgreSQL connection to Supabase.

    Callers are responsible for closing the returned connection (or prefer using
    the `db_connection` / `reusable_db_connection` context managers).
    """
    cfg = config if config is not None else load_supabase_config()
    resolved_timeout = connect_timeout if connect_timeout is not None else get_db_connect_timeout()
    if cfg.sslmode not in {"require", "verify-ca", "verify-full"}:
        raise DatabaseConnectionError(
            "Insecure database SSL mode is not permitted; SSL mode 'require' or stricter is mandatory.",
            operation="db_connect",
        )

    cid = generate_correlation_id()
    try:
        return psycopg.connect(**cfg.to_connect_kwargs(connect_timeout=resolved_timeout))
    except psycopg.OperationalError as exc:
        msg_lower = str(exc).lower()
        logger.warning(
            "PostgreSQL connect failed [cid=%s type=%s sqlstate=%s].",
            cid,
            type(exc).__name__,
            getattr(exc, "sqlstate", None),
        )
        if "timeout" in msg_lower or "timed out" in msg_lower:
            raise DatabaseTimeoutError(
                "Timed out connecting to Supabase PostgreSQL database. "
                "Verify network connectivity and try again.",
                operation="db_connect",
                correlation_id=cid,
                retryable=True,
            ) from None
        raise DatabaseConnectionError(
            f"Unable to connect to Supabase PostgreSQL database ({type(exc).__name__}). "
            "Verify network access, host/port, SSL configuration, and credentials.",
            operation="db_connect",
            correlation_id=cid,
        ) from None
    except psycopg.Error as exc:
        logger.warning(
            "PostgreSQL error during connect [cid=%s type=%s sqlstate=%s].",
            cid,
            type(exc).__name__,
            getattr(exc, "sqlstate", None),
        )
        raise DatabaseConnectionError(
            f"Unable to connect to Supabase PostgreSQL database ({type(exc).__name__}). "
            "Verify network access, host/port, SSL configuration, and credentials.",
            operation="db_connect",
            correlation_id=cid,
        ) from None
    except OSError as exc:
        logger.warning("Network error during PostgreSQL connect [cid=%s type=%s].", cid, type(exc).__name__)
        raise DatabaseConnectionError(
            f"Network error while connecting to Supabase PostgreSQL ({type(exc).__name__}).",
            operation="db_connect",
            correlation_id=cid,
        ) from None


def close_connection(conn: psycopg.Connection | None) -> None:
    """Safely close a psycopg connection if it is open."""
    if conn is None:
        return
    try:
        if not conn.closed:
            conn.close()
    except psycopg.Error:
        # Suppress teardown errors so original workflow errors are not masked.
        pass


def close_reusable_connection() -> None:
    """Close the cached server-side Supabase connection, if open."""
    global _SHARED_CONN, _SHARED_LAST_USED
    with _POOL_LOCK:
        conn = _SHARED_CONN
        _SHARED_CONN = None
        _SHARED_LAST_USED = 0.0
    close_connection(conn)


atexit.register(close_reusable_connection)


@contextmanager
def db_connection(
    config: SupabaseConfig | None = None,
    *,
    connect_timeout: int | None = None,
) -> Iterator[psycopg.Connection]:
    """Context manager that yields a fresh Supabase PostgreSQL connection and closes it."""
    conn = get_db_connection(config=config, connect_timeout=connect_timeout)
    try:
        yield conn
    finally:
        close_connection(conn)


@contextmanager
def reusable_db_connection(
    config: SupabaseConfig | None = None,
    *,
    connect_timeout: int | None = None,
) -> Iterator[psycopg.Connection]:
    """Thread-safe reusable SSL connection context manager avoiding repeated SSL handshakes."""
    global _SHARED_CONN, _SHARED_LAST_USED
    with _POOL_LOCK:
        conn = _SHARED_CONN
        need_new = conn is None or conn.closed or getattr(conn, "broken", False)

        if not need_new and conn is not None:
            now = time.monotonic()
            if now - _SHARED_LAST_USED > _HEALTH_CHECK_INTERVAL_SECONDS:
                try:
                    conn.execute("SELECT 1;")
                except (psycopg.Error, OSError):
                    close_connection(conn)
                    _SHARED_CONN = None
                    need_new = True

        if need_new:
            conn = get_db_connection(config=config, connect_timeout=connect_timeout)
            _SHARED_CONN = conn

        try:
            yield conn
            # Keep connection clean in IDLE state for the next caller.
            if not conn.closed and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                conn.rollback()
            _SHARED_LAST_USED = time.monotonic()
        except (psycopg.OperationalError, psycopg.InterfaceError, OSError) as exc:
            cid = generate_correlation_id()
            logger.warning(
                "Reusable PostgreSQL connection error [cid=%s type=%s sqlstate=%s].",
                cid,
                type(exc).__name__,
                getattr(exc, "sqlstate", None),
            )
            close_connection(conn)
            _SHARED_CONN = None
            _SHARED_LAST_USED = 0.0
            raise DatabaseConnectionError(
                f"Database connection error during operation ({type(exc).__name__}).",
                operation="db_query",
                correlation_id=cid,
            ) from None
        except Exception:
            if not conn.closed and not getattr(conn, "broken", False):
                try:
                    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                        conn.rollback()
                except psycopg.Error:
                    close_connection(conn)
                    _SHARED_CONN = None
                    _SHARED_LAST_USED = 0.0
            raise
