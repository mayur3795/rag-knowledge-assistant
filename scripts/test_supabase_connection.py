"""Read-only verification script for Supabase PostgreSQL and pgvector setup."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import ConfigurationError, load_supabase_config
from src.database import DatabaseConnectionError, db_connection


def verify_supabase_connection() -> int:
    """Run read-only connectivity and schema checks against Supabase PostgreSQL."""
    try:
        config = load_supabase_config()
    except ConfigurationError as exc:
        print(f"[FAIL] Configuration error: {exc}")
        return 1

    print("[OK] Configuration loaded successfully.")

    try:
        with db_connection(config=config) as conn:
            with conn.cursor() as cur:
                # 1. Basic connectivity check
                cur.execute("SELECT 1;")
                row = cur.fetchone()
                if not row or row[0] != 1:
                    print("[FAIL] SELECT 1 did not return expected result.")
                    return 1
                print("[OK] SELECT 1 succeeded.")

                # 2. Verify current database name
                cur.execute("SELECT current_database();")
                db_row = cur.fetchone()
                current_db = db_row[0] if db_row else None
                if current_db != config.dbname:
                    print(
                        f"[FAIL] Current database mismatch: expected '{config.dbname}', "
                        f"got '{current_db}'."
                    )
                    return 1
                print(f"[OK] Connected database verified: {current_db}")

                # 3. Verify pgvector extension
                cur.execute(
                    "SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';"
                )
                ext_row = cur.fetchone()
                if not ext_row:
                    print("[FAIL] pgvector extension ('vector') is not installed.")
                    return 1
                print(f"[OK] pgvector extension enabled (version {ext_row[1]}).")

                # 4. Verify required tables exist
                for table_name in ("public.documents", "public.document_chunks"):
                    cur.execute("SELECT to_regclass(%s);", (table_name,))
                    tbl_row = cur.fetchone()
                    if not tbl_row or tbl_row[0] is None:
                        print(f"[FAIL] Required table '{table_name}' does not exist.")
                        return 1
                    print(f"[OK] Table exists: {table_name}")

                # 5. Verify embedding column type is vector(384)
                cur.execute(
                    """
                    SELECT format_type(a.atttypid, a.atttypmod)
                    FROM pg_attribute a
                    JOIN pg_class c ON a.attrelid = c.oid
                    JOIN pg_namespace n ON c.relnamespace = n.oid
                    WHERE n.nspname = 'public'
                      AND c.relname = 'document_chunks'
                      AND a.attname = 'embedding'
                      AND NOT a.attisdropped;
                    """
                )
                col_row = cur.fetchone()
                col_type = col_row[0] if col_row else None
                if col_type != "vector(384)":
                    print(
                        "[FAIL] Column public.document_chunks.embedding has unexpected type: "
                        f"expected 'vector(384)', got '{col_type}'."
                    )
                    return 1
                print("[OK] Column public.document_chunks.embedding type verified: vector(384)")

        print("[OK] Connection closed safely. All Supabase verification checks passed.")
        return 0
    except DatabaseConnectionError as exc:
        print(f"[FAIL] Database connection error: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] Unexpected verification error ({type(exc).__name__}).")
        return 1


if __name__ == "__main__":
    raise SystemExit(verify_supabase_connection())
