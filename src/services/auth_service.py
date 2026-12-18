"""Supabase Auth authentication, session lifecycle, and profile authorization service."""

from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import datetime
from typing import Any

import requests

from src.config import (
    ConfigurationError,
    SupabaseAuthConfig,
    configure_stateless_http_session,
    load_supabase_auth_config,
)
from src.exceptions import (
    AuthenticationBaseError,
    AuthorizationBaseError,
    execute_with_retry,
    generate_correlation_id,
    is_transient_http_status,
)
from src.models.auth import AuthSession, UserProfile, UserRole
from src.observability import METRICS

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_EMAIL_LENGTH = 254
MIN_PASSWORD_LENGTH = 6
MAX_PASSWORD_LENGTH = 128
_JWT_FRAGMENT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}")
_URL_FRAGMENT_RE = re.compile(r"https?://\S+")


class AuthenticationError(AuthenticationBaseError, RuntimeError):
    """Raised when authentication credentials, tokens, or sessions are missing or invalid."""


class SessionExpiredError(AuthenticationError):
    """Raised when an access/refresh token has expired and cannot be renewed."""


class AuthorizationError(AuthorizationBaseError, PermissionError):
    """Raised when an authenticated user lacks permission for an action."""


class AccountDisabledError(AuthorizationError):
    """Raised when a disabled user attempts to access protected application features."""


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise AuthenticationError("Invalid timestamp received from authentication profile.")


def _validate_email(email: str) -> str:
    if not isinstance(email, str):
        raise AuthenticationError("Please enter a valid email address.")
    cleaned = email.strip()
    if len(cleaned) > MAX_EMAIL_LENGTH or not _EMAIL_RE.match(cleaned):
        raise AuthenticationError("Please enter a valid email address.")
    return cleaned.lower()


def _validate_password(password: str, *, require_min_length: bool) -> str:
    if not isinstance(password, str) or not password:
        raise AuthenticationError("Password is required.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AuthenticationError(
            f"Password must not exceed {MAX_PASSWORD_LENGTH} characters."
        )
    if require_min_length and len(password) < MIN_PASSWORD_LENGTH:
        raise AuthenticationError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    return password


def _parse_profile_row(row: dict[str, Any]) -> UserProfile:
    raw_role = str(row.get("role", "user")).lower()
    role: UserRole = "admin" if raw_role == "admin" else "user"
    return UserProfile(
        id=str(row["id"]),
        email=str(row.get("email", "")),
        full_name=str(row.get("full_name", "")),
        role=role,
        is_active=bool(row.get("is_active", False)),
        created_at=_parse_dt(row["created_at"]),
        updated_at=_parse_dt(row["updated_at"]),
    )


class AuthService:
    """Handles Supabase Auth signup, login, refresh, logout, reset, and profile checks."""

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
        """Lazily load Supabase Auth configuration from `.env`."""
        if self._config is None:
            self._config = load_supabase_auth_config()
        return self._config

    def _auth_headers(self, access_token: str | None = None) -> dict[str, str]:
        headers = {
            "apikey": self.config.anon_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        return headers

    @staticmethod
    def _extract_error_message(resp: requests.Response, default_msg: str) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict):
                for key in ("error_description", "msg", "message", "error"):
                    val = data.get(key)
                    if isinstance(val, str) and val.strip():
                        cleaned = " ".join(val.split())
                        if _JWT_FRAGMENT_RE.search(cleaned) or _URL_FRAGMENT_RE.search(cleaned):
                            return default_msg
                        if len(cleaned) > 200:
                            return cleaned[:197].rstrip() + "..."
                        return cleaned
        except ValueError:
            pass
        return default_msg

    @staticmethod
    def _parse_json(resp: requests.Response, error_msg: str, *, operation: str, correlation_id: str) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            logger.warning(
                "Malformed JSON from Supabase Auth [cid=%s op=%s http=%s].",
                correlation_id,
                operation,
                resp.status_code,
            )
            raise AuthenticationError(
                error_msg,
                operation=operation,
                correlation_id=correlation_id,
                http_status=resp.status_code,
            ) from exc

    def _fetch_profile(self, access_token: str, user_id: str) -> UserProfile:
        """Fetch authoritative user profile and role from `public.user_profiles` under RLS."""
        cid = generate_correlation_id()
        url = f"{self.config.supabase_url}/rest/v1/user_profiles"
        headers = self._auth_headers(access_token)
        params = {"id": f"eq.{user_id}", "select": "*"}
        timeout = self.config.timeout_seconds

        def _get() -> requests.Response:
            return self._session.get(url, headers=headers, params=params, timeout=timeout)

        try:
            resp = execute_with_retry(
                "fetch_user_profile",
                _get,
                idempotent=True,
                should_retry_result=lambda r: is_transient_http_status(r.status_code),
            )
        except requests.RequestException as exc:
            logger.warning("Profile lookup failed [cid=%s type=%s].", cid, type(exc).__name__)
            raise AuthenticationError(
                f"Unable to verify user profile ({type(exc).__name__}).",
                operation="fetch_user_profile",
                correlation_id=cid,
                retryable=True,
            ) from None

        if resp.status_code == 401:
            raise SessionExpiredError(
                "Your session has expired. Please sign in again.",
                operation="fetch_user_profile",
                correlation_id=cid,
                http_status=401,
            )
        if resp.status_code >= 400:
            raise AuthenticationError(
                self._extract_error_message(resp, "Unable to load user profile."),
                operation="fetch_user_profile",
                correlation_id=cid,
                http_status=resp.status_code,
            )

        rows = self._parse_json(
            resp,
            "Unable to load user profile.",
            operation="fetch_user_profile",
            correlation_id=cid,
        )
        if not isinstance(rows, list) or not rows:
            raise AuthenticationError(
                "User profile record not found.",
                operation="fetch_user_profile",
                correlation_id=cid,
            )
        return _parse_profile_row(rows[0])

    def _build_session_from_token_payload(self, data: dict[str, Any]) -> AuthSession:
        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token", "")
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        user_id = str(user.get("id") or "")
        email = str(user.get("email") or "")

        if not isinstance(access_token, str) or not access_token or not user_id:
            raise AuthenticationError("Authentication response missing valid session token.")

        expires_at_raw = data.get("expires_at")
        if isinstance(expires_at_raw, (int, float)):
            expires_at = int(expires_at_raw)
        else:
            expires_in = int(data.get("expires_in") or 3600)
            expires_at = int(time.time()) + expires_in

        profile = self._fetch_profile(access_token, user_id)
        if not profile.is_active:
            self._best_effort_logout(access_token)
            raise AccountDisabledError(
                "Your account has been disabled. Please contact an administrator."
            )

        return AuthSession(
            access_token=access_token,
            refresh_token=str(refresh_token or ""),
            expires_at=expires_at,
            user_id=user_id,
            email=email or profile.email,
            token_type=str(data.get("token_type") or "bearer"),
            profile=profile,
        )

    def _best_effort_logout(self, access_token: str) -> None:
        try:
            self._session.post(
                f"{self.config.supabase_url}/auth/v1/logout",
                headers=self._auth_headers(access_token),
                timeout=min(5.0, self.config.timeout_seconds),
            )
        except requests.RequestException:
            pass

    def sign_up(
        self,
        email: str,
        password: str,
        *,
        full_name: str = "",
    ) -> tuple[AuthSession | None, str]:
        """Register a new standard user (`role='user'` enforced by database trigger)."""
        cleaned_email = _validate_email(email)
        validated_password = _validate_password(password, require_min_length=True)

        clean_name = full_name.strip()[:120]
        url = f"{self.config.supabase_url}/auth/v1/signup"
        payload = {
            "email": cleaned_email,
            "password": validated_password,
            # Never pass a role field; DB trigger unconditionally sets role='user'.
            "data": {"full_name": clean_name},
        }

        try:
            resp = self._session.post(
                url,
                headers=self._auth_headers(),
                json=payload,
                timeout=self.config.timeout_seconds,
            )
        except ConfigurationError:
            raise
        except requests.RequestException as exc:
            raise AuthenticationError(
                f"Unable to reach Supabase Auth service ({type(exc).__name__})."
            ) from None

        if resp.status_code >= 400:
            raise AuthenticationError(
                self._extract_error_message(resp, "Account registration failed.")
            )

        data = self._parse_json(
            resp,
            "Invalid response from authentication server during sign-up.",
            operation="sign_up",
            correlation_id=generate_correlation_id(),
        )
        if isinstance(data, dict) and data.get("access_token"):
            session = self._build_session_from_token_payload(data)
            logger.info("Registered and signed in user_id=%s.", session.user_id)
            return session, "Account created and signed in."

        logger.info("Registered new user awaiting email verification.")
        return None, (
            "Account created. Please check your email and verify your address before signing in."
        )

    def sign_in(self, email: str, password: str) -> AuthSession:
        """Authenticate an existing user via Supabase Auth password grant."""
        cleaned_email = _validate_email(email)
        validated_password = _validate_password(password, require_min_length=False)

        url = f"{self.config.supabase_url}/auth/v1/token"
        try:
            resp = self._session.post(
                url,
                headers=self._auth_headers(),
                params={"grant_type": "password"},
                json={"email": cleaned_email, "password": validated_password},
                timeout=self.config.timeout_seconds,
            )
        except ConfigurationError:
            raise
        except requests.RequestException as exc:
            raise AuthenticationError(
                f"Unable to reach Supabase Auth service ({type(exc).__name__})."
            ) from None

        cid = generate_correlation_id()
        if resp.status_code >= 400:
            msg = self._extract_error_message(resp, "Invalid email or password.")
            METRICS.increment("auth_failures_total")
            logger.warning("Sign-in failed [cid=%s op=sign_in http=%s].", cid, resp.status_code)
            raise AuthenticationError(msg, operation="sign_in", correlation_id=cid, http_status=resp.status_code)

        payload = self._parse_json(resp, "Invalid authentication response.", operation="sign_in", correlation_id=cid)
        session = self._build_session_from_token_payload(payload)
        logger.info("User signed in: user_id=%s, role=%s.", session.user_id, session.profile.role if session.profile else "unknown")
        return session

    def refresh_session(self, refresh_token: str) -> AuthSession:
        """Renew an expired session using a Supabase Auth refresh token."""
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            raise SessionExpiredError("Missing refresh token. Please sign in again.")

        url = f"{self.config.supabase_url}/auth/v1/token"
        try:
            resp = self._session.post(
                url,
                headers=self._auth_headers(),
                params={"grant_type": "refresh_token"},
                json={"refresh_token": refresh_token.strip()},
                timeout=self.config.timeout_seconds,
            )
        except ConfigurationError:
            raise
        except requests.RequestException as exc:
            raise SessionExpiredError(
                f"Unable to refresh authentication session ({type(exc).__name__})."
            ) from None

        if resp.status_code >= 400:
            raise SessionExpiredError(
                self._extract_error_message(resp, "Session expired. Please sign in again.")
            )

        payload = self._parse_json(
            resp,
            "Session refresh failed due to an invalid response.",
            operation="refresh_session",
            correlation_id=generate_correlation_id(),
        )
        return self._build_session_from_token_payload(payload)

    def validate_session(
        self,
        session: AuthSession | None,
        *,
        verify_remote: bool = True,
    ) -> AuthSession:
        """Validate session token, refresh if needed, and verify active profile."""
        if session is None or not isinstance(session, AuthSession):
            raise AuthenticationError("Authentication required. Please sign in.")
        if not session.access_token or not session.access_token.strip():
            raise AuthenticationError("Invalid session: missing access token.")

        active_session = session
        if active_session.is_expired():
            if not active_session.refresh_token:
                raise SessionExpiredError("Your session has expired. Please sign in again.")
            return self.refresh_session(active_session.refresh_token)

        if not verify_remote:
            if active_session.profile is not None and not active_session.profile.is_active:
                raise AccountDisabledError(
                    "Your account has been disabled. Please contact an administrator."
                )
            return active_session

        cid = generate_correlation_id()
        auth_url = f"{self.config.supabase_url}/auth/v1/user"
        auth_headers = self._auth_headers(active_session.access_token)
        timeout = self.config.timeout_seconds

        def _check_user() -> requests.Response:
            return self._session.get(auth_url, headers=auth_headers, timeout=timeout)

        try:
            resp = execute_with_retry(
                "validate_session",
                _check_user,
                idempotent=True,
                should_retry_result=lambda r: is_transient_http_status(r.status_code),
            )
        except ConfigurationError:
            raise
        except requests.RequestException as exc:
            logger.warning("Session validation failed [cid=%s type=%s].", cid, type(exc).__name__)
            raise AuthenticationError(
                f"Unable to validate authentication token ({type(exc).__name__}).",
                operation="validate_session",
                correlation_id=cid,
                retryable=True,
            ) from None

        if resp.status_code == 401:
            if active_session.refresh_token:
                return self.refresh_session(active_session.refresh_token)
            raise SessionExpiredError(
                "Your session is invalid or expired. Please sign in again.",
                operation="validate_session",
                correlation_id=cid,
                http_status=401,
            )
        if resp.status_code >= 400:
            raise AuthenticationError(
                "Authentication verification failed.",
                operation="validate_session",
                correlation_id=cid,
                http_status=resp.status_code,
            )

        user_data = self._parse_json(
            resp,
            "Authentication verification failed.",
            operation="validate_session",
            correlation_id=cid,
        )
        verified_uid = str(user_data.get("id") or "")
        if not verified_uid or verified_uid != active_session.user_id:
            raise AuthenticationError("Token user identity mismatch.")

        profile = self._fetch_profile(active_session.access_token, verified_uid)
        if not profile.is_active:
            self._best_effort_logout(active_session.access_token)
            raise AccountDisabledError(
                "Your account has been disabled. Please contact an administrator."
            )

        return AuthSession(
            access_token=active_session.access_token,
            refresh_token=active_session.refresh_token,
            expires_at=active_session.expires_at,
            user_id=verified_uid,
            email=str(user_data.get("email") or profile.email),
            token_type=active_session.token_type,
            profile=profile,
        )

    def sign_out(self, session: AuthSession | None) -> None:
        """Sign out the current user session cleanly."""
        if session is not None and session.access_token:
            self._best_effort_logout(session.access_token)

    def request_password_reset(self, email: str) -> str:
        """Trigger a Supabase Auth password reset email."""
        cleaned_email = _validate_email(email)
        url = f"{self.config.supabase_url}/auth/v1/recover"
        try:
            resp = self._session.post(
                url,
                headers=self._auth_headers(),
                json={"email": cleaned_email},
                timeout=self.config.timeout_seconds,
            )
        except ConfigurationError:
            raise
        except requests.RequestException as exc:
            raise AuthenticationError(
                f"Unable to reach Supabase Auth service ({type(exc).__name__})."
            ) from None

        if resp.status_code >= 400:
            raise AuthenticationError(
                self._extract_error_message(resp, "Unable to send password reset email.")
            )
        return "If an account exists for that email, a password reset link has been sent."

    def update_own_profile(self, session: AuthSession | None, *, full_name: str) -> UserProfile:
        """Update only the authenticated user's own `full_name` (roles remain immutable)."""
        valid = self.validate_session(session)
        clean_name = full_name.strip()[:120]
        url = f"{self.config.supabase_url}/rest/v1/user_profiles"
        try:
            resp = self._session.patch(
                url,
                headers={
                    **self._auth_headers(valid.access_token),
                    "Prefer": "return=representation",
                },
                params={"id": f"eq.{valid.user_id}"},
                json={"full_name": clean_name},
                timeout=self.config.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise AuthenticationError(
                f"Unable to update profile ({type(exc).__name__})."
            ) from None

        if resp.status_code >= 400:
            raise AuthenticationError(
                self._extract_error_message(resp, "Profile update failed.")
            )
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            raise AuthenticationError("Profile update returned no record.")
        return _parse_profile_row(rows[0])

    def require_admin(self, session: AuthSession | None) -> AuthSession:
        """Verify session remotely and enforce server-authoritative admin role."""
        valid = self.validate_session(session)
        if valid.profile is None or valid.profile.role != "admin" or not valid.profile.is_active:
            METRICS.increment("authz_failures_total")
            logger.warning("Admin authorization denied [op=require_admin user_id=%s].", valid.user_id)
            raise AuthorizationError("Administrator privileges are required for this action.")
        return valid

    def admin_list_users(self, session: AuthSession | None) -> list[UserProfile]:
        """List user profiles via protected `admin_list_users` RPC (no document access)."""
        admin_session = self.require_admin(session)
        url = f"{self.config.supabase_url}/rest/v1/rpc/admin_list_users"
        try:
            resp = self._session.post(
                url,
                headers=self._auth_headers(admin_session.access_token),
                json={},
                timeout=self.config.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise AuthenticationError(
                f"Unable to load users list ({type(exc).__name__})."
            ) from None

        if resp.status_code == 403:
            raise AuthorizationError("Administrator privileges are required.")
        if resp.status_code >= 400:
            raise AuthenticationError(
                self._extract_error_message(resp, "Failed to list user profiles.")
            )
        return [_parse_profile_row(row) for row in resp.json()]

    def admin_set_user_active(
        self,
        session: AuthSession | None,
        target_user_id: str,
        is_active: bool,
    ) -> UserProfile:
        """Enable or disable another user account via protected `admin_set_user_active` RPC."""
        admin_session = self.require_admin(session)
        if not isinstance(target_user_id, str) or not target_user_id.strip():
            raise ValueError("target_user_id is required.")
        cleaned_target_id = target_user_id.strip()
        if cleaned_target_id == admin_session.user_id:
            raise AuthorizationError("Administrators cannot disable their own account.")
        try:
            normalized_target_id = str(uuid.UUID(cleaned_target_id))
        except ValueError as exc:
            raise ValueError("target_user_id must be a valid UUID.") from exc

        url = f"{self.config.supabase_url}/rest/v1/rpc/admin_set_user_active"
        try:
            resp = self._session.post(
                url,
                headers=self._auth_headers(admin_session.access_token),
                json={"target_user_id": normalized_target_id, "active": bool(is_active)},
                timeout=self.config.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise AuthenticationError(
                f"Unable to update user status ({type(exc).__name__})."
            ) from None

        if resp.status_code == 403:
            raise AuthorizationError("Administrator privileges are required.")
        if resp.status_code >= 400:
            raise AuthenticationError(
                self._extract_error_message(resp, "Failed to update user active status.")
            )
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            raise AuthenticationError("Target user was not found.")
        return _parse_profile_row(rows[0])
