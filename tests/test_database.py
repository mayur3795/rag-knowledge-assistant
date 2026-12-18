"""Unit tests for Supabase database connection management and verification script."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import psycopg

from scripts.test_supabase_connection import verify_supabase_connection
from src.config import SupabaseConfig
from src.database import (
    DatabaseConnectionError,
    close_reusable_connection,
    db_connection,
    get_db_connection,
    reusable_db_connection,
)


TEST_CONFIG = SupabaseConfig(
    host="db.example.supabase.co",
    port=5432,
    dbname="postgres",
    user="postgres",
    password="super-secret-password",
    sslmode="require",
)


class TestDatabaseConnection(unittest.TestCase):
    """Tests for `get_db_connection`, `db_connection`, and verification script."""

    def test_successful_connection_and_cleanup(self) -> None:
        mock_conn = MagicMock(spec=psycopg.Connection)
        mock_conn.closed = False

        with patch("src.database.psycopg.connect", return_value=mock_conn) as mock_connect:
            with db_connection(config=TEST_CONFIG, connect_timeout=5) as conn:
                self.assertIs(conn, mock_conn)

        mock_connect.assert_called_once_with(
            host="db.example.supabase.co",
            port=5432,
            dbname="postgres",
            user="postgres",
            password="super-secret-password",
            sslmode="require",
            connect_timeout=5,
        )
        mock_conn.close.assert_called_once()

    def test_connection_closed_even_when_body_raises(self) -> None:
        mock_conn = MagicMock(spec=psycopg.Connection)
        mock_conn.closed = False

        with patch("src.database.psycopg.connect", return_value=mock_conn):
            with self.assertRaises(RuntimeError):
                with db_connection(config=TEST_CONFIG):
                    raise RuntimeError("query failed")

        mock_conn.close.assert_called_once()

    def test_connection_failure_wrapped_without_exposing_secrets(self) -> None:
        secret_msg = "FATAL: password authentication failed for user postgres super-secret-password"
        with patch(
            "src.database.psycopg.connect",
            side_effect=psycopg.OperationalError(secret_msg),
        ):
            with self.assertRaises(DatabaseConnectionError) as ctx:
                get_db_connection(config=TEST_CONFIG)

        error_text = str(ctx.exception)
        self.assertIn("OperationalError", error_text)
        self.assertNotIn("super-secret-password", error_text)

    def test_network_os_error_wrapped_safely(self) -> None:
        with patch(
            "src.database.psycopg.connect",
            side_effect=OSError("Network is unreachable"),
        ):
            with self.assertRaises(DatabaseConnectionError) as ctx:
                get_db_connection(config=TEST_CONFIG)

        self.assertIn("OSError", str(ctx.exception))

    def test_insecure_sslmode_rejected_by_database_layer(self) -> None:
        insecure_cfg = SupabaseConfig(
            host="db.example.supabase.co",
            port=5432,
            dbname="postgres",
            user="postgres",
            password="super-secret-password",
            sslmode="disable",
        )
        with self.assertRaises(DatabaseConnectionError):
            get_db_connection(config=insecure_cfg)

    def test_verification_script_success_with_mocked_database(self) -> None:
        mock_cursor = MagicMock()
        mock_cursor.fetchone.side_effect = [
            (1,),
            ("postgres",),
            ("vector", "0.8.0"),
            ("public.documents",),
            ("public.document_chunks",),
            ("vector(384)",),
        ]

        mock_conn = MagicMock(spec=psycopg.Connection)
        mock_conn.closed = False
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

        stdout_buffer = io.StringIO()
        with (
            patch("scripts.test_supabase_connection.load_supabase_config", return_value=TEST_CONFIG),
            patch("src.database.psycopg.connect", return_value=mock_conn),
            redirect_stdout(stdout_buffer),
        ):
            exit_code = verify_supabase_connection()

        output = stdout_buffer.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("SELECT 1 succeeded", output)
        self.assertIn("pgvector extension enabled", output)
        self.assertIn("vector(384)", output)
        self.assertNotIn("super-secret-password", output)
        self.assertNotIn("db.example.supabase.co", output)
        mock_conn.close.assert_called_once()

    def test_reusable_db_connection_reuses_healthy_connection(self) -> None:
        close_reusable_connection()
        mock_conn = MagicMock(spec=psycopg.Connection)
        mock_conn.closed = False
        mock_conn.broken = False
        mock_conn.info.transaction_status = psycopg.pq.TransactionStatus.IDLE

        try:
            with patch("src.database.psycopg.connect", return_value=mock_conn) as mock_connect:
                with reusable_db_connection(config=TEST_CONFIG) as conn1:
                    self.assertIs(conn1, mock_conn)
                with reusable_db_connection(config=TEST_CONFIG) as conn2:
                    self.assertIs(conn2, mock_conn)

            mock_connect.assert_called_once()
        finally:
            close_reusable_connection()


if __name__ == "__main__":
    unittest.main()
