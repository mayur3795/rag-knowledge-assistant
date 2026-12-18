"""Unit tests for Supabase configuration loading and validation."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import ConfigurationError, SupabaseConfig, load_supabase_config


VALID_ENV = {
    "SUPABASE_DB_HOST": "db.example.supabase.co",
    "SUPABASE_DB_PORT": "5432",
    "SUPABASE_DB_NAME": "postgres",
    "SUPABASE_DB_USER": "postgres",
    "SUPABASE_DB_PASSWORD": "super-secret-password",
    "SUPABASE_DB_SSLMODE": "require",
}


class TestSupabaseConfig(unittest.TestCase):
    """Tests for `load_supabase_config` and `SupabaseConfig`."""

    def test_load_supabase_config_success_from_env(self) -> None:
        with patch.dict(os.environ, VALID_ENV, clear=True):
            cfg = load_supabase_config(load_env=False)

        self.assertIsInstance(cfg, SupabaseConfig)
        self.assertEqual(cfg.host, "db.example.supabase.co")
        self.assertEqual(cfg.port, 5432)
        self.assertEqual(cfg.dbname, "postgres")
        self.assertEqual(cfg.user, "postgres")
        self.assertEqual(cfg.password, "super-secret-password")
        self.assertEqual(cfg.sslmode, "require")

    def test_load_supabase_config_success_from_dotenv_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                "\n".join(f"{k}={v}" for k, v in VALID_ENV.items()) + "\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = load_supabase_config(env_path=env_file, load_env=True)

        self.assertEqual(cfg.host, "db.example.supabase.co")
        self.assertEqual(cfg.port, 5432)
        self.assertEqual(cfg.sslmode, "require")

    def test_password_never_exposed_in_repr_or_str(self) -> None:
        with patch.dict(os.environ, VALID_ENV, clear=True):
            cfg = load_supabase_config(load_env=False)

        self.assertNotIn("super-secret-password", repr(cfg))
        self.assertNotIn("super-secret-password", str(cfg))
        self.assertIn("***", str(cfg))

    def test_missing_environment_variables_raises_clear_error(self) -> None:
        partial_env = {
            "SUPABASE_DB_PORT": "5432",
            "SUPABASE_DB_NAME": "postgres",
            "SUPABASE_DB_USER": "postgres",
            "SUPABASE_DB_SSLMODE": "require",
        }
        with patch.dict(os.environ, partial_env, clear=True):
            with self.assertRaises(ConfigurationError) as ctx:
                load_supabase_config(load_env=False)

        message = str(ctx.exception)
        self.assertIn("SUPABASE_DB_HOST", message)
        self.assertIn("SUPABASE_DB_PASSWORD", message)

    def test_whitespace_only_variable_treated_as_missing(self) -> None:
        env = dict(VALID_ENV)
        env["SUPABASE_DB_PASSWORD"] = "   "
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigurationError) as ctx:
                load_supabase_config(load_env=False)

        self.assertIn("SUPABASE_DB_PASSWORD", str(ctx.exception))

    def test_invalid_port_non_numeric(self) -> None:
        env = dict(VALID_ENV)
        env["SUPABASE_DB_PORT"] = "not-a-port"
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigurationError) as ctx:
                load_supabase_config(load_env=False)

        self.assertIn("SUPABASE_DB_PORT", str(ctx.exception))

    def test_invalid_port_out_of_range(self) -> None:
        for bad_port in ("0", "-1", "65536"):
            env = dict(VALID_ENV)
            env["SUPABASE_DB_PORT"] = bad_port
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ConfigurationError) as ctx:
                    load_supabase_config(load_env=False)
            self.assertIn("SUPABASE_DB_PORT", str(ctx.exception))

    def test_invalid_sslmode_rejected(self) -> None:
        for bad_ssl in ("disable", "allow", "prefer", "invalid"):
            env = dict(VALID_ENV)
            env["SUPABASE_DB_SSLMODE"] = bad_ssl
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ConfigurationError) as ctx:
                    load_supabase_config(load_env=False)
            self.assertIn("SUPABASE_DB_SSLMODE", str(ctx.exception))

    def test_service_role_key_rejected_in_anon_key_and_startup_validation(self) -> None:
        import base64
        import json
        from src.config import load_supabase_auth_config, validate_startup_config

        header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
        payload = base64.urlsafe_b64encode(json.dumps({"role": "service_role"}).encode()).decode().rstrip("=")
        fake_sr_jwt = f"{header}.{payload}.signature"

        with patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_ANON_KEY": fake_sr_jwt,
            },
            clear=True,
        ):
            with self.assertRaises(ConfigurationError):
                load_supabase_auth_config(load_env=False)

        with patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_ANON_KEY": "sb_publishable_safe_key",
                "OLLAMA_BASE_URL": "http://localhost:11434",
            },
            clear=True,
        ):
            summary = validate_startup_config(load_env=False)
        self.assertTrue(summary["supabase_configured"])
        self.assertNotIn("sb_publishable_safe_key", str(summary))

        # Verify .env.example contains zero real secrets and .gitignore ignores .env
        repo_root = Path(__file__).resolve().parent.parent
        env_example = (repo_root / ".env.example").read_text(encoding="utf-8")
        gitignore = (repo_root / ".gitignore").read_text(encoding="utf-8")
        self.assertNotIn("eyJ", env_example)
        self.assertIn(".env", gitignore)


if __name__ == "__main__":
    unittest.main()
