"""Live PostgreSQL RLS and privilege-escalation verification inside a rolled-back transaction."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import psycopg

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.database import db_connection


def _switch_jwt(cur: psycopg.Cursor, user_id: str | None, role: str = "authenticated") -> None:
    if role == "anon":
        cur.execute("RESET ROLE;")
        cur.execute("SET LOCAL ROLE anon;")
        cur.execute("SET LOCAL request.jwt.claims TO '{}';")
        return

    cur.execute("RESET ROLE;")
    cur.execute("SET LOCAL ROLE authenticated;")
    claims = json.dumps({"sub": user_id, "role": "authenticated"})
    cur.execute("SELECT set_config('request.jwt.claims', %s, true);", (claims,))


def verify_live_rls() -> int:
    """Verify database-level ownership, RLS, role protection, and disabled-user blocking."""
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    vec_literal = "[" + ",".join(["0.05"] * 384) + "]"

    with db_connection() as conn:
        try:
            with conn.cursor() as cur:
                # 1. Create two synthetic auth.users (User A attempts role='admin' in signup metadata!)
                cur.execute(
                    """
                    INSERT INTO auth.users (id, email, raw_user_meta_data, aud, role)
                    VALUES
                        (%s::uuid, %s, '{"full_name": "Alice", "role": "admin"}'::jsonb, 'authenticated', 'authenticated'),
                        (%s::uuid, %s, '{"full_name": "Bob"}'::jsonb, 'authenticated', 'authenticated');
                    """,
                    (user_a, f"alice_{user_a[:8]}@example.com", user_b, f"bob_{user_b[:8]}@example.com"),
                )

                # Confirm trigger ignored user-supplied role='admin' and forced role='user'
                cur.execute(
                    "SELECT role, is_active, full_name FROM public.user_profiles WHERE id = %s::uuid;",
                    (user_a,),
                )
                prof_a = cur.fetchone()
                assert prof_a == ("user", True, "Alice"), f"Unexpected profile A: {prof_a}"
                print("[OK] Signup trigger enforced role='user' despite metadata role='admin'.")

                # 2. User A ingests a document via SECURITY INVOKER RPC
                _switch_jwt(cur, user_a)
                chunks_json = json.dumps(
                    [
                        {
                            "chunk_index": 0,
                            "content": "Alice confidential document content.",
                            "page_number": 1,
                            "embedding": vec_literal,
                            "metadata": {"page_numbers": [1]},
                        }
                    ]
                )
                cur.execute(
                    "SELECT id::text, user_id::text, status, chunk_count FROM public.ingest_document_with_chunks(%s, %s, %s, %s::jsonb);",
                    ("alice_secret.pdf", "pdf", 512, chunks_json),
                )
                doc_a_row = cur.fetchone()
                assert doc_a_row is not None and doc_a_row[1] == user_a and doc_a_row[2] == "completed"
                doc_a_id = doc_a_row[0]

                cur.execute("SELECT document_id::text, file_name FROM public.match_document_chunks(%s::vector, 3, 0.35, NULL);", (vec_literal,))
                hits_a = cur.fetchall()
                assert len(hits_a) == 1 and hits_a[0][0] == doc_a_id
                print("[OK] User A ingested and retrieved own document via RLS-enforced RPC.")

                # User A cannot self-promote or call admin RPCs
                cur.execute("SAVEPOINT sp1;")
                try:
                    cur.execute("UPDATE public.user_profiles SET role = 'admin' WHERE id = %s::uuid;", (user_a,))
                    raise AssertionError("User A should not be able to update role")
                except psycopg.errors.InsufficientPrivilege:
                    cur.execute("ROLLBACK TO SAVEPOINT sp1;")
                    print("[OK] Blocked User A self-promotion to admin (42501).")

                cur.execute("SAVEPOINT sp2;")
                try:
                    cur.execute("SELECT * FROM public.admin_list_users();")
                    raise AssertionError("User A should not access admin_list_users")
                except psycopg.errors.InsufficientPrivilege:
                    cur.execute("ROLLBACK TO SAVEPOINT sp2;")
                    print("[OK] Blocked User A from calling admin_list_users (42501).")

                # 3. User B cross-user isolation tests
                _switch_jwt(cur, user_b)
                cur.execute("SELECT COUNT(*) FROM public.documents;")
                assert cur.fetchone()[0] == 0, "User B must see 0 documents owned by User A"
                cur.execute("SELECT COUNT(*) FROM public.document_chunks;")
                assert cur.fetchone()[0] == 0, "User B must see 0 chunks owned by User A"
                cur.execute(
                    "SELECT COUNT(*) FROM public.match_document_chunks(%s::vector, 3, 0.0, %s::uuid);",
                    (vec_literal, doc_a_id),
                )
                assert cur.fetchone()[0] == 0, "User B must retrieve 0 chunks from User A's document_id"

                cur.execute("DELETE FROM public.documents WHERE id = %s::uuid;", (doc_a_id,))
                assert cur.rowcount == 0, "User B must not delete User A's document"

                cur.execute("SAVEPOINT sp3;")
                try:
                    cur.execute(
                        "INSERT INTO public.documents (user_id, file_name, file_type, file_size, status) VALUES (%s::uuid, 'spoof.txt', 'txt', 10, 'completed');",
                        (user_a,),
                    )
                    raise AssertionError("User B must not spoof user_id=User A on insert")
                except psycopg.errors.InsufficientPrivilege:
                    cur.execute("ROLLBACK TO SAVEPOINT sp3;")

                cur.execute("SAVEPOINT sp4;")
                try:
                    cur.execute(
                        "INSERT INTO public.document_chunks (document_id, chunk_index, content, embedding) VALUES (%s::uuid, 99, 'evil', %s::vector);",
                        (doc_a_id, vec_literal),
                    )
                    raise AssertionError("User B must not insert chunks into User A's document")
                except psycopg.errors.InsufficientPrivilege:
                    cur.execute("ROLLBACK TO SAVEPOINT sp4;")
                print("[OK] Verified User B cannot read, search, spoof, insert into, or delete User A records.")

                # 4. Anon access denied
                _switch_jwt(cur, None, role="anon")
                cur.execute("SAVEPOINT sp5;")
                try:
                    cur.execute("SELECT * FROM public.documents;")
                    raise AssertionError("anon must not select documents")
                except psycopg.errors.InsufficientPrivilege:
                    cur.execute("ROLLBACK TO SAVEPOINT sp5;")
                    print("[OK] Blocked anon access to documents (42501).")

                # 5. Admin privileges + privacy boundary + disabling User A
                cur.execute("RESET ROLE;")
                cur.execute("UPDATE public.user_profiles SET role = 'admin' WHERE id = %s::uuid;", (user_b,))

                _switch_jwt(cur, user_b)
                cur.execute("SELECT COUNT(*) FROM public.admin_list_users();")
                assert cur.fetchone()[0] >= 2
                cur.execute("SELECT COUNT(*) FROM public.documents;")
                assert cur.fetchone()[0] == 0, "Admin must NOT access User A's private documents"
                cur.execute("SELECT is_active FROM public.admin_set_user_active(%s::uuid, false);", (user_a,))
                assert cur.fetchone()[0] is False
                print("[OK] Admin listed users and disabled User A without accessing User A's documents.")

                # Disabled User A blocked from protected features
                _switch_jwt(cur, user_a)
                cur.execute("SELECT COUNT(*) FROM public.documents;")
                assert cur.fetchone()[0] == 0, "Disabled User A must see 0 documents"
                cur.execute("SAVEPOINT sp6;")
                try:
                    cur.execute("SELECT * FROM public.match_document_chunks(%s::vector, 3, 0.0, NULL);", (vec_literal,))
                    raise AssertionError("Disabled user must not run match_document_chunks")
                except psycopg.errors.InsufficientPrivilege:
                    cur.execute("ROLLBACK TO SAVEPOINT sp6;")
                    print("[OK] Blocked disabled User A from protected retrieval RPC (42501).")

            return 0
        finally:
            conn.rollback()
            print("[OK] Rolled back synthetic RLS test transaction (0 rows persisted).")


if __name__ == "__main__":
    raise SystemExit(verify_live_rls())
