"""Centralized application error taxonomy, correlation helpers, and bounded retries."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import TypeVar

import requests

logger = logging.getLogger(__name__)

T = TypeVar("T")

TRANSIENT_HTTP_STATUS_CODES: frozenset[int] = frozenset({408, 429, 502, 503, 504})
DEFAULT_RETRY_ATTEMPTS = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 0.25
MAX_RETRY_BACKOFF_SECONDS = 2.0


def generate_correlation_id() -> str:
    """Return a compact, non-sensitive 8-character correlation ID for diagnostics."""
    return uuid.uuid4().hex[:8]


class AppError(Exception):
    """Base application exception carrying safe user text and internal diagnostics."""

    def __init__(
        self,
        message: str = "",
        *,
        operation: str | None = None,
        correlation_id: str | None = None,
        http_status: int | None = None,
        pg_code: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.user_message = message
        self.operation = operation
        self.correlation_id = correlation_id
        self.http_status = http_status
        self.pg_code = pg_code
        self.retryable = retryable


class AuthenticationBaseError(AppError):
    """Base category for authentication and session lifecycle failures."""


class AuthorizationBaseError(AppError):
    """Base category for permission, role, and ownership authorization failures."""


class ValidationError(AppError, ValueError):
    """Base category for invalid user, API, or document validation inputs."""


class ConfigurationBaseError(AppError):
    """Base category for missing or invalid application configuration."""


class ExternalServiceError(AppError):
    """Base category for failures talking to upstream services (Supabase, Ollama)."""


class DatabaseError(ExternalServiceError, RuntimeError):
    """Base category for PostgreSQL and PostgREST persistence errors."""


class DatabaseConnectionError(DatabaseError):
    """Raised when connecting to or reaching Supabase PostgreSQL / PostgREST fails."""


class DatabaseTimeoutError(DatabaseError):
    """Raised when a database or PostgREST operation exceeds its timeout."""


class DatabaseConstraintError(DatabaseError):
    """Raised when PostgreSQL rejects invalid RPC input or violates a table constraint."""


class DuplicateRecordError(DatabaseConstraintError):
    """Raised when inserting a record that violates a unique constraint."""


class RecordNotFoundError(DatabaseError):
    """Raised when a requested database record does not exist or is inaccessible."""


class DocumentError(AppError):
    """Base category for document upload, validation, and extraction failures."""


class DocumentTooLargeError(DocumentError):
    """Raised when an uploaded document exceeds maximum allowed byte size."""


class DocumentProcessingError(DocumentError):
    """Raised when PDF/TXT parsing, cleaning, or chunking fails."""


class EmbeddingBaseError(AppError):
    """Base category for local embedding model loading or vector generation failures."""


class RetrievalError(AppError):
    """Base category for semantic retrieval validation or search errors."""


class LLMError(ExternalServiceError, RuntimeError):
    """Base category for local Ollama LLM service failures."""


class LLMUnavailableError(LLMError):
    """Raised when the local Ollama HTTP service cannot be reached."""


class CitationValidationError(ValidationError):
    """Raised when generated answers contain unverifiable or malformed citations."""


def is_transient_http_status(status_code: int) -> bool:
    """Return True if an HTTP status code represents a safely retryable transient failure."""
    return status_code in TRANSIENT_HTTP_STATUS_CODES


def format_safe_user_error(exc: BaseException, *, default_message: str) -> str:
    """Return a clean user-facing error message without exposing internal stack or secrets."""
    if isinstance(exc, AppError) and str(exc).strip():
        return str(exc)
    return default_message


def execute_with_retry(
    operation: str,
    func: Callable[[], T],
    *,
    idempotent: bool = False,
    max_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
    retry_exceptions: tuple[type[BaseException], ...] = (
        requests.Timeout,
        requests.ConnectionError,
    ),
    should_retry_result: Callable[[T], bool] | None = None,
) -> T:
    """Execute an operation with strictly bounded retries only for safe transient failures.

    Non-idempotent operations never retry automatically unless `idempotent=True`.
    Authentication, authorization, and validation errors are never retried.
    """
    attempts = max(1, min(max_attempts, 3)) if idempotent else 1
    bounded_backoff = max(0.0, min(backoff_seconds, MAX_RETRY_BACKOFF_SECONDS))

    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            result = func()
        except retry_exceptions as exc:
            last_exc = exc
            if attempt >= attempts:
                raise
            delay = bounded_backoff * attempt
            logger.warning(
                "Transient failure during %s (%s); retrying attempt %d/%d in %.2fs.",
                operation,
                type(exc).__name__,
                attempt + 1,
                attempts,
                delay,
            )
            if delay > 0:
                time.sleep(delay)
            continue

        if should_retry_result is not None and should_retry_result(result) and attempt < attempts:
            delay = bounded_backoff * attempt
            logger.warning(
                "Transient response during %s; retrying attempt %d/%d in %.2fs.",
                operation,
                attempt + 1,
                attempts,
                delay,
            )
            if delay > 0:
                time.sleep(delay)
            continue

        return result

    assert last_exc is not None
    raise last_exc
