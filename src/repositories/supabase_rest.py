"""Stateless per-request Supabase PostgREST client authenticated with user JWTs."""

from __future__ import annotations

import logging
from typing import Any

import requests

from src.config import (
    ConfigurationError,
    SupabaseAuthConfig,
    configure_stateless_http_session,
    load_supabase_auth_config,
)
from src.exceptions import (
    DatabaseConnectionError,
    DatabaseConstraintError,
    DatabaseError,
    DatabaseTimeoutError,
    DuplicateRecordError,
    RecordNotFoundError,
    execute_with_retry,
    generate_correlation_id,
    is_transient_http_status,
)
from src.services.auth_service import AuthenticationError, AuthorizationError, SessionExpiredError

logger = logging.getLogger(__name__)
_IDEMPOTENT_RPCS: frozenset[str] = frozenset({"match_document_chunks", "list_user_documents"})


class SupabaseRestClient:
    """Executes PostgREST table and RPC operations strictly under a user's JWT."""

    def __init__(
        self,
        config: SupabaseAuthConfig | None = None,
        *,
        http_session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._session = configure_stateless_http_session(http_session or requests.Session())

    @property
    def config(self) -> SupabaseAuthConfig:
        """Lazily load and validate Supabase Auth/REST configuration."""
        if self._config is None:
            self._config = load_supabase_auth_config()
        return self._config

    def _headers(self, access_token: str, *, extra: dict[str, str] | None = None) -> dict[str, str]:
        if not access_token or not access_token.strip():
            raise AuthenticationError("Authentication required: missing access token.")
        headers = {
            "apikey": self.config.anon_key,
            "Authorization": f"Bearer {access_token.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _handle_error_response(
        self,
        resp: requests.Response,
        *,
        operation: str,
        correlation_id: str,
    ) -> None:
        """Map PostgREST HTTP and PostgreSQL SQLSTATE errors safely without leaking internals."""
        code = resp.status_code
        pg_code = ""
        msg = ""
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                pg_code = str(payload.get("code") or "")
                msg = str(payload.get("message") or payload.get("hint") or "")
        except ValueError:
            pass

        logger.warning(
            "Supabase PostgREST error [cid=%s op=%s http=%s pg_code=%s].",
            correlation_id,
            operation,
            code,
            pg_code or "none",
        )

        if code == 401:
            raise SessionExpiredError(
                "Authentication token is invalid or expired. Please sign in again.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
            )
        if code == 403 or pg_code == "42501":
            raise AuthorizationError(
                msg or "Access denied by database authorization policy.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
                pg_code=pg_code or None,
            )
        if pg_code == "23505" or code == 409:
            raise DuplicateRecordError(
                "A duplicate record already exists in the database.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
                pg_code=pg_code or None,
            )
        if pg_code in {"22023", "23514", "22P02"}:
            raise DatabaseConstraintError(
                "Database rejected invalid request parameters or constraint values.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
                pg_code=pg_code,
            )
        if code in {408, 504} or pg_code == "57014":
            raise DatabaseTimeoutError(
                "Supabase database request timed out. Please try again in a moment.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
                pg_code=pg_code or None,
                retryable=True,
            )
        if code == 404 or pg_code == "PGRST116":
            raise RecordNotFoundError(
                "The requested database resource was not found.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
                pg_code=pg_code or None,
            )
        if code in {500, 502, 503}:
            raise DatabaseConnectionError(
                "Supabase service is temporarily unavailable. Please try again shortly.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=code,
                pg_code=pg_code or None,
                retryable=code in {502, 503},
            )
        raise DatabaseError(
            f"Supabase REST request failed (HTTP {code}, code={pg_code or 'none'}).",
            operation=operation,
            correlation_id=correlation_id,
            http_status=code,
            pg_code=pg_code or None,
        )

    @staticmethod
    def _parse_json_body(
        resp: requests.Response,
        *,
        operation: str,
        correlation_id: str,
    ) -> Any:
        if not getattr(resp, "content", b""):
            return None
        try:
            return resp.json()
        except ValueError as exc:
            logger.warning(
                "Malformed JSON from Supabase PostgREST [cid=%s op=%s http=%s].",
                correlation_id,
                operation,
                resp.status_code,
            )
            raise DatabaseError(
                "Received an invalid response from Supabase.",
                operation=operation,
                correlation_id=correlation_id,
                http_status=resp.status_code,
            ) from exc

    def rpc(
        self,
        access_token: str,
        function_name: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotent: bool | None = None,
    ) -> Any:
        """Invoke a PostgreSQL RPC function via PostgREST under the caller's JWT."""
        cid = generate_correlation_id()
        operation = f"rpc/{function_name}"
        url = f"{self.config.supabase_url}/rest/v1/rpc/{function_name}"
        headers = self._headers(access_token)
        body = payload or {}
        timeout = self.config.timeout_seconds
        is_safe_retry = (
            (function_name in _IDEMPOTENT_RPCS)
            if idempotent is None
            else idempotent
        )

        def _send() -> requests.Response:
            return self._session.post(
                url,
                headers=headers,
                json=body,
                timeout=timeout,
            )

        try:
            resp = execute_with_retry(
                operation,
                _send,
                idempotent=is_safe_retry,
                should_retry_result=lambda r: is_transient_http_status(r.status_code),
            )
        except ConfigurationError:
            raise
        except requests.Timeout as exc:
            logger.warning("Supabase PostgREST timeout [cid=%s op=%s].", cid, operation)
            raise DatabaseTimeoutError(
                "Supabase PostgREST request timed out. Please try again.",
                operation=operation,
                correlation_id=cid,
                retryable=is_safe_retry,
            ) from exc
        except requests.RequestException as exc:
            logger.warning(
                "Supabase PostgREST network error [cid=%s op=%s type=%s].",
                cid,
                operation,
                type(exc).__name__,
            )
            raise DatabaseConnectionError(
                f"Unable to reach Supabase PostgREST endpoint ({type(exc).__name__}).",
                operation=operation,
                correlation_id=cid,
                retryable=is_safe_retry,
            ) from None

        if resp.status_code >= 400:
            self._handle_error_response(resp, operation=operation, correlation_id=cid)

        return self._parse_json_body(resp, operation=operation, correlation_id=cid)

    def request(
        self,
        access_token: str,
        method: str,
        resource_path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        """Perform an authenticated PostgREST table request under the caller's JWT."""
        cid = generate_correlation_id()
        upper_method = method.upper()
        clean_path = resource_path.lstrip("/")
        operation = f"{upper_method} {clean_path}"
        url = f"{self.config.supabase_url}/rest/v1/{clean_path}"
        headers = self._headers(access_token, extra=extra_headers)
        timeout = self.config.timeout_seconds
        is_safe_retry = upper_method in {"GET", "HEAD"}

        def _send() -> requests.Response:
            return self._session.request(
                method=upper_method,
                url=url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=timeout,
            )

        try:
            resp = execute_with_retry(
                operation,
                _send,
                idempotent=is_safe_retry,
                should_retry_result=lambda r: is_transient_http_status(r.status_code),
            )
        except ConfigurationError:
            raise
        except requests.Timeout as exc:
            logger.warning("Supabase PostgREST timeout [cid=%s op=%s].", cid, operation)
            raise DatabaseTimeoutError(
                "Supabase PostgREST request timed out. Please try again.",
                operation=operation,
                correlation_id=cid,
                retryable=is_safe_retry,
            ) from exc
        except requests.RequestException as exc:
            logger.warning(
                "Supabase PostgREST network error [cid=%s op=%s type=%s].",
                cid,
                operation,
                type(exc).__name__,
            )
            raise DatabaseConnectionError(
                f"Unable to reach Supabase PostgREST endpoint ({type(exc).__name__}).",
                operation=operation,
                correlation_id=cid,
                retryable=is_safe_retry,
            ) from None

        if resp.status_code >= 400:
            self._handle_error_response(resp, operation=operation, correlation_id=cid)

        return self._parse_json_body(resp, operation=operation, correlation_id=cid)
