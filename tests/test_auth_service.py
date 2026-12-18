"""Unit tests for SupabaseAuthConfig, AuthService, roles, and session lifecycle."""

from __future__ import annotations

import os
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import requests

from src.config import ConfigurationError, SupabaseAuthConfig, load_supabase_auth_config
from src.models.auth import AuthSession
from src.services.auth_service import (
    AccountDisabledError,
    AuthenticationError,
    AuthorizationError,
    AuthService,
    SessionExpiredError,
)


def _resp(status_code: int = 200, json_data: object = None) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = json_data
    return r


def _profile_row(
    uid: str,
    email: str,
    *,
    role: str = "user",
    is_active: bool = True,
    full_name: str = "User",
) -> dict:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).isoformat()
    return {
        "id": uid,
        "email": email,
        "full_name": full_name,
        "role": role,
        "is_active": is_active,
        "created_at": now,
        "updated_at": now,
    }


class TestAuthService(unittest.TestCase):
    """Positive and negative tests for `AuthService` and `SupabaseAuthConfig`."""

    def setUp(self) -> None:
        self.cfg = SupabaseAuthConfig(
            supabase_url="https://testproj.supabase.co",
            anon_key="anon-public-key",
        )

    def test_auth_config_derives_url_and_redacts_anon_key(self) -> None:
        with patch.dict(
            os.environ,
            {
                "SUPABASE_DB_HOST": "db.myproj.supabase.co",
                "SUPABASE_ANON_KEY": "secret-anon-key",
            },
            clear=True,
        ):
            cfg = load_supabase_auth_config(load_env=False)
        self.assertEqual(cfg.supabase_url, "https://myproj.supabase.co")
        self.assertNotIn("secret-anon-key", str(cfg))
        self.assertNotIn("secret-anon-key", repr(cfg))

        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigurationError):
                load_supabase_auth_config(load_env=False)

    def test_signup_user_a_and_user_b_never_allows_role_selection(self) -> None:
        session_http = MagicMock(spec=requests.Session)
        session_http.post.return_value = _resp(
            200,
            {
                "access_token": "jwt-a",
                "refresh_token": "ref-a",
                "expires_in": 3600,
                "user": {"id": "user-a", "email": "alice@example.com"},
            },
        )
        session_http.get.return_value = _resp(
            200,
            [_profile_row("user-a", "alice@example.com", role="user", full_name="Alice")],
        )

        auth = AuthService(self.cfg, http_session=session_http)
        auth_sess, msg = auth.sign_up("Alice@example.com", "strongpass123", full_name="Alice")

        self.assertIsNotNone(auth_sess)
        self.assertEqual(auth_sess.profile.role, "user")
        sent_payload = session_http.post.call_args.kwargs["json"]
        self.assertNotIn("role", sent_payload["data"])
        self.assertNotIn("jwt-a", str(auth_sess))

        # Email verification required path (no access_token returned)
        session_http.post.return_value = _resp(200, {"id": "user-b", "email": "bob@example.com"})
        sess_b, msg_b = auth.sign_up("bob@example.com", "strongpass123", full_name="Bob")
        self.assertIsNone(sess_b)
        self.assertIn("verify your address", msg_b.lower())

    def test_login_logout_and_disabled_user_rejection(self) -> None:
        session_http = MagicMock(spec=requests.Session)
        session_http.post.return_value = _resp(
            200,
            {
                "access_token": "jwt-a",
                "refresh_token": "ref-a",
                "expires_in": 3600,
                "user": {"id": "user-a", "email": "alice@example.com"},
            },
        )
        session_http.get.return_value = _resp(
            200,
            [_profile_row("user-a", "alice@example.com", role="user", is_active=True)],
        )

        auth = AuthService(self.cfg, http_session=session_http)
        sess = auth.sign_in("alice@example.com", "strongpass123")
        self.assertEqual(sess.user_id, "user-a")

        auth.sign_out(sess)
        self.assertEqual(session_http.post.call_count, 2)

        # Disabled user cannot sign in
        session_http.get.return_value = _resp(
            200,
            [_profile_row("user-a", "alice@example.com", role="user", is_active=False)],
        )
        with self.assertRaises(AccountDisabledError):
            auth.sign_in("alice@example.com", "strongpass123")

    def test_expired_invalid_and_refresh_tokens(self) -> None:
        session_http = MagicMock(spec=requests.Session)
        auth = AuthService(self.cfg, http_session=session_http)

        # Expired token with no refresh token -> SessionExpiredError
        expired = AuthSession(
            access_token="expired-jwt",
            refresh_token="",
            expires_at=int(time.time()) - 100,
            user_id="user-a",
            email="alice@example.com",
        )
        with self.assertRaises(SessionExpiredError):
            auth.validate_session(expired)

        # Expired token with valid refresh token -> refreshes cleanly
        expired_with_ref = AuthSession(
            access_token="expired-jwt",
            refresh_token="valid-refresh",
            expires_at=int(time.time()) - 100,
            user_id="user-a",
            email="alice@example.com",
        )
        session_http.post.return_value = _resp(
            200,
            {
                "access_token": "new-jwt",
                "refresh_token": "new-ref",
                "expires_in": 3600,
                "user": {"id": "user-a", "email": "alice@example.com"},
            },
        )
        session_http.get.return_value = _resp(
            200,
            [_profile_row("user-a", "alice@example.com", role="user")],
        )
        refreshed = auth.validate_session(expired_with_ref)
        self.assertEqual(refreshed.access_token, "new-jwt")

        # Invalid refresh token -> SessionExpiredError
        session_http.post.return_value = _resp(400, {"error": "Invalid Refresh Token"})
        with self.assertRaises(SessionExpiredError):
            auth.refresh_session("bad-refresh")

        # Invalid remote access token without refresh -> SessionExpiredError / AuthenticationError
        bad_sess = AuthSession(
            access_token="tampered-jwt",
            refresh_token="",
            expires_at=int(time.time()) + 3600,
            user_id="user-a",
            email="alice@example.com",
        )
        session_http.get.return_value = _resp(401, {"error": "invalid token"})
        with self.assertRaises(SessionExpiredError):
            auth.validate_session(bad_sess)

    def test_role_escalation_and_admin_authorization(self) -> None:
        session_http = MagicMock(spec=requests.Session)
        auth = AuthService(self.cfg, http_session=session_http)

        # Normal user attempting admin action -> AuthorizationError
        user_sess = AuthSession(
            access_token="jwt-user",
            refresh_token="ref",
            expires_at=int(time.time()) + 3600,
            user_id="user-a",
            email="alice@example.com",
        )
        session_http.get.side_effect = [
            _resp(200, {"id": "user-a", "email": "alice@example.com"}),
            _resp(200, [_profile_row("user-a", "alice@example.com", role="user")]),
        ]
        with self.assertRaises(AuthorizationError):
            auth.admin_list_users(user_sess)

        # update_own_profile only sends full_name (never role/is_active)
        session_http.get.side_effect = [
            _resp(200, {"id": "user-a", "email": "alice@example.com"}),
            _resp(200, [_profile_row("user-a", "alice@example.com", role="user")]),
        ]
        session_http.patch.return_value = _resp(
            200,
            [_profile_row("user-a", "alice@example.com", role="user", full_name="Alice Updated")],
        )
        updated = auth.update_own_profile(user_sess, full_name="Alice Updated")
        self.assertEqual(updated.role, "user")
        patch_json = session_http.patch.call_args.kwargs["json"]
        self.assertEqual(patch_json, {"full_name": "Alice Updated"})

        # Admin cannot disable self
        admin_sess = AuthSession(
            access_token="jwt-admin",
            refresh_token="ref",
            expires_at=int(time.time()) + 3600,
            user_id="admin-1",
            email="admin@example.com",
        )
        session_http.get.side_effect = [
            _resp(200, {"id": "admin-1", "email": "admin@example.com"}),
            _resp(200, [_profile_row("admin-1", "admin@example.com", role="admin")]),
        ]
        with self.assertRaises(AuthorizationError):
            auth.admin_set_user_active(admin_sess, "admin-1", False)

    def test_input_length_limits_error_sanitization_uuid_and_cookie_isolation(self) -> None:
        import http.client
        import urllib.request
        from src.repositories.supabase_rest import SupabaseRestClient

        # Cookie persistence disabled on real requests.Session singletons (Fix 9.1-L2)
        real_auth = AuthService(self.cfg)
        real_rest = SupabaseRestClient(self.cfg)
        for client_session in (real_auth._session, real_rest._session):
            hdrs = http.client.HTTPMessage()
            hdrs.add_header(
                "Set-Cookie",
                "sb_sess=secret-cookie; Domain=testproj.supabase.co; Path=/; Secure",
            )
            fake_resp = MagicMock()
            fake_resp.info.return_value = hdrs
            req = urllib.request.Request("https://testproj.supabase.co/auth/v1/user")
            client_session.cookies.extract_cookies(fake_resp, req)
            self.assertEqual(len(client_session.cookies), 0)

        # Overlong email & password rejected (Fix 9.1-L3)
        session_http = MagicMock(spec=requests.Session)
        auth = AuthService(self.cfg, http_session=session_http)
        long_email = ("a" * 250) + "@example.com"
        with self.assertRaises(AuthenticationError):
            auth.sign_in(long_email, "validpass")
        with self.assertRaises(AuthenticationError):
            auth.sign_in("alice@example.com", "x" * 129)

        # Sensitive JWT/URL fragments stripped from upstream error messages
        session_http.post.return_value = _resp(
            400,
            {"error_description": "Upstream https://internal.local token eyJhbGciOiJIUzI1NiJ9 failed"},
        )
        with self.assertRaises(AuthenticationError) as ctx:
            auth.sign_in("alice@example.com", "wrongpass")
        self.assertEqual(str(ctx.exception), "Invalid email or password.")

        # Non-UUID target rejected locally before RPC (Fix 9.1-L3)
        admin_uid = "11111111-1111-1111-1111-111111111111"
        admin_sess = AuthSession(
            access_token="jwt-admin",
            refresh_token="ref",
            expires_at=int(time.time()) + 3600,
            user_id=admin_uid,
            email="admin@example.com",
        )
        session_http.get.side_effect = [
            _resp(200, {"id": admin_uid, "email": "admin@example.com"}),
            _resp(200, [_profile_row(admin_uid, "admin@example.com", role="admin")]),
        ]
        session_http.post.reset_mock()
        with self.assertRaises(ValueError):
            auth.admin_set_user_active(admin_sess, "not-a-uuid", False)
        session_http.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
