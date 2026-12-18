"""Trusted server-side CLI to promote or demote an existing user to/from admin.

Requires server-side `.env` PostgreSQL credentials. Never expose this capability
in the Streamlit frontend or unauthenticated HTTP endpoints.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.database import db_connection


def set_user_role(email: str, role: str) -> int:
    """Update a user's role in `public.user_profiles` by email."""
    cleaned_email = email.strip().lower()
    if role not in {"admin", "user"}:
        print(f"[FAIL] Invalid role '{role}'. Allowed: admin, user.")
        return 1

    with db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.user_profiles
                    SET role = %s,
                        updated_at = now()
                    WHERE lower(email) = %s
                    RETURNING id::text, email, role, is_active;
                    """,
                    (role, cleaned_email),
                )
                row = cur.fetchone()

    if not row:
        print(f"[FAIL] No user profile found for email '{cleaned_email}'. Sign up first.")
        return 1

    print(f"[OK] Updated user id={row[0]} email={row[1]} role={row[2]} active={row[3]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage user roles server-side.")
    parser.add_argument("--email", required=True, help="Target user email address.")
    parser.add_argument(
        "--role",
        default="admin",
        choices=["admin", "user"],
        help="Target role (default: admin).",
    )
    args = parser.parse_args()
    return set_user_role(args.email, args.role)


if __name__ == "__main__":
    raise SystemExit(main())
