"""Typed authentication, user profile, and session models."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

UserRole = Literal["user", "admin"]


@dataclass(frozen=True)
class UserProfile:
    """Server-authoritative user profile stored in `public.user_profiles`."""

    id: str
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class AuthSession:
    """Authenticated Supabase user session with redacted secret tokens."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: int
    user_id: str
    email: str
    token_type: str = "bearer"
    profile: UserProfile | None = None

    def __str__(self) -> str:
        role = self.profile.role if self.profile else "unknown"
        return (
            f"AuthSession(user_id={self.user_id!r}, email={self.email!r}, "
            f"role={role!r}, access_token='***', refresh_token='***')"
        )

    def is_expired(self, *, leeway_seconds: int = 30) -> bool:
        """Return True if the JWT access token is expired or within refresh leeway."""
        return int(time.time()) >= (self.expires_at - leeway_seconds)
