"""Server-side configuration loader and validator for Supabase PostgreSQL."""

from __future__ import annotations

import base64
import http.cookiejar
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv

from src.exceptions import ConfigurationBaseError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"

REQUIRED_SUPABASE_VARS: tuple[str, ...] = (
    "SUPABASE_DB_HOST",
    "SUPABASE_DB_PORT",
    "SUPABASE_DB_NAME",
    "SUPABASE_DB_USER",
    "SUPABASE_DB_PASSWORD",
    "SUPABASE_DB_SSLMODE",
)

ALLOWED_SSL_MODES: frozenset[str] = frozenset({"require", "verify-ca", "verify-full"})


class ConfigurationError(ConfigurationBaseError, ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class SupabaseConfig:
    """Validated Supabase PostgreSQL connection settings."""

    host: str
    port: int
    dbname: str
    user: str
    password: str = field(repr=False)
    sslmode: str = "require"

    def __str__(self) -> str:
        """Return a redacted representation that never exposes secrets."""
        return (
            f"SupabaseConfig(host={self.host!r}, port={self.port}, "
            f"dbname={self.dbname!r}, user={self.user!r}, "
            f"password='***', sslmode={self.sslmode!r})"
        )

    def to_connect_kwargs(self, *, connect_timeout: int = 10) -> dict[str, str | int]:
        """Build keyword arguments for psycopg.connect."""
        return {
            "host": self.host,
            "port": self.port,
            "dbname": self.dbname,
            "user": self.user,
            "password": self.password,
            "sslmode": self.sslmode,
            "connect_timeout": connect_timeout,
        }


def _get_trimmed_env(name: str) -> str:
    """Read an environment variable and return its stripped string value."""
    return os.getenv(name, "").strip()


def load_supabase_config(
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    *,
    load_env: bool = True,
    override: bool = False,
) -> SupabaseConfig:
    """Load and validate Supabase PostgreSQL configuration from environment variables.

    Args:
        env_path: Optional path to a `.env` file. Defaults to project root `.env`.
        load_env: Whether to load variables from `env_path` via `python-dotenv`.
        override: Whether `.env` values override already-set process environment variables.

    Returns:
        A validated `SupabaseConfig` instance.

    Raises:
        ConfigurationError: If required variables are missing or invalid.
    """
    if load_env and env_path is not None:
        load_dotenv(dotenv_path=Path(env_path), override=override)

    values: dict[str, str] = {name: _get_trimmed_env(name) for name in REQUIRED_SUPABASE_VARS}
    missing = [name for name, val in values.items() if not val]
    if missing:
        raise ConfigurationError(
            "Missing required Supabase environment variable(s): "
            + ", ".join(missing)
        )

    raw_port = values["SUPABASE_DB_PORT"]
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ConfigurationError(
            "Invalid SUPABASE_DB_PORT: must be an integer between 1 and 65535."
        ) from exc

    if not 1 <= port <= 65535:
        raise ConfigurationError(
            "Invalid SUPABASE_DB_PORT: must be between 1 and 65535."
        )

    sslmode = values["SUPABASE_DB_SSLMODE"].lower()
    if sslmode not in ALLOWED_SSL_MODES:
        allowed = ", ".join(sorted(ALLOWED_SSL_MODES))
        raise ConfigurationError(
            f"Invalid SUPABASE_DB_SSLMODE: SSL is required (allowed values: {allowed})."
        )

    return SupabaseConfig(
        host=values["SUPABASE_DB_HOST"],
        port=port,
        dbname=values["SUPABASE_DB_NAME"],
        user=values["SUPABASE_DB_USER"],
        password=values["SUPABASE_DB_PASSWORD"],
        sslmode=sslmode,
    )


@dataclass(frozen=True)
class SupabaseAuthConfig:
    """Validated Supabase Auth & PostgREST HTTP client configuration."""

    supabase_url: str
    anon_key: str = field(repr=False)
    timeout_seconds: float = 15.0

    def __str__(self) -> str:
        """Return a redacted representation that never exposes the API key."""
        return (
            f"SupabaseAuthConfig(supabase_url={self.supabase_url!r}, "
            f"anon_key='***', timeout_seconds={self.timeout_seconds})"
        )


def _is_service_role_jwt(token: str) -> bool:
    """Return True if a Supabase JWT carries role='service_role'."""
    if not token.startswith("eyJ") or token.count(".") < 2:
        return False
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        data = json.loads(decoded)
        return isinstance(data, dict) and str(data.get("role", "")).lower() == "service_role"
    except Exception:  # noqa: BLE001
        return False


def _derive_supabase_url_from_db_host() -> str:
    """Derive https://<ref>.supabase.co when SUPABASE_DB_HOST is a direct Supabase host."""
    host = _get_trimmed_env("SUPABASE_DB_HOST")
    if host.startswith("db.") and host.endswith(".supabase.co"):
        parts = host.split(".")
        if len(parts) == 4 and parts[1]:
            return f"https://{parts[1]}.supabase.co"
    return ""


def load_supabase_auth_config(
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    *,
    load_env: bool = True,
    override: bool = False,
) -> SupabaseAuthConfig:
    """Load and validate SUPABASE_URL and SUPABASE_ANON_KEY for Auth & PostgREST.

    Never reads or exposes any privileged service-role key.
    """
    if load_env and env_path is not None:
        load_dotenv(dotenv_path=Path(env_path), override=override)

    supabase_url = _get_trimmed_env("SUPABASE_URL") or _derive_supabase_url_from_db_host()
    anon_key = _get_trimmed_env("SUPABASE_ANON_KEY")

    missing: list[str] = []
    if not supabase_url:
        missing.append("SUPABASE_URL")
    if not anon_key:
        missing.append("SUPABASE_ANON_KEY")
    if missing:
        raise ConfigurationError(
            "Missing required Supabase Auth environment variable(s): " + ", ".join(missing)
        )

    service_role_val = _get_trimmed_env("SUPABASE_SERVICE_ROLE")
    if (service_role_val and anon_key == service_role_val) or _is_service_role_jwt(anon_key):
        raise ConfigurationError(
            "SUPABASE_ANON_KEY must be the public anon/publishable key, "
            "never the privileged service_role key."
        )

    cleaned_url = supabase_url.rstrip("/")
    parsed = urlparse(cleaned_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigurationError(
            "Invalid SUPABASE_URL: must be a valid https:// Supabase project URL."
        )

    raw_timeout = _get_trimmed_env("SUPABASE_AUTH_TIMEOUT_SECONDS")
    timeout_seconds = 15.0
    if raw_timeout:
        try:
            timeout_seconds = float(raw_timeout)
        except ValueError as exc:
            raise ConfigurationError(
                "Invalid SUPABASE_AUTH_TIMEOUT_SECONDS: must be a positive number."
            ) from exc
        if timeout_seconds <= 0:
            raise ConfigurationError(
                "Invalid SUPABASE_AUTH_TIMEOUT_SECONDS: must be greater than 0."
            )

    return SupabaseAuthConfig(
        supabase_url=cleaned_url,
        anon_key=anon_key,
        timeout_seconds=timeout_seconds,
    )


def configure_stateless_http_session(http_session: Any) -> Any:
    """Disable cookie storage on a shared requests.Session to prevent cross-user state."""
    cookies = getattr(http_session, "cookies", None)
    if isinstance(cookies, http.cookiejar.CookieJar):
        cookies.clear()
        cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
    return http_session


MAX_DB_UPLOAD_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB server RPC ceiling
MAX_DB_CHUNKS_PER_DOCUMENT = 2000
MAX_FILENAME_LENGTH = 255
DEFAULT_MAX_UPLOAD_SIZE_MB = 10.0
DEFAULT_MAX_PDF_PAGES = 200
DEFAULT_MAX_EXTRACTED_TEXT_CHARS = 500_000
DEFAULT_MAX_CHUNKS_PER_DOCUMENT = 2000
DEFAULT_MAX_CHUNK_CHARS = 8000
DEFAULT_CHUNK_BATCH_SIZE = 100


@dataclass(frozen=True)
class ResourceLimitsConfig:
    """Authoritative file-processing, chunking, and DB batch resource limits."""

    max_upload_size_bytes: int = int(DEFAULT_MAX_UPLOAD_SIZE_MB * 1024 * 1024)
    max_txt_size_bytes: int = int(DEFAULT_MAX_UPLOAD_SIZE_MB * 1024 * 1024)
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES
    max_extracted_text_chars: int = DEFAULT_MAX_EXTRACTED_TEXT_CHARS
    max_chunks_per_document: int = DEFAULT_MAX_CHUNKS_PER_DOCUMENT
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS
    chunk_batch_size: int = DEFAULT_CHUNK_BATCH_SIZE
    max_filename_length: int = MAX_FILENAME_LENGTH

    def __post_init__(self) -> None:
        if self.max_upload_size_bytes <= 0 or self.max_upload_size_bytes > MAX_DB_UPLOAD_SIZE_BYTES:
            raise ConfigurationError(
                f"MAX_UPLOAD_SIZE_MB must be > 0 and <= {MAX_DB_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB."
            )
        if self.max_txt_size_bytes <= 0 or self.max_txt_size_bytes > self.max_upload_size_bytes:
            raise ConfigurationError(
                "MAX_TXT_SIZE_MB must be > 0 and <= MAX_UPLOAD_SIZE_MB."
            )
        if self.max_pdf_pages < 1 or self.max_pdf_pages > DEFAULT_MAX_PDF_PAGES:
            raise ConfigurationError(
                f"MAX_PDF_PAGES must be between 1 and {DEFAULT_MAX_PDF_PAGES}."
            )
        if self.max_extracted_text_chars < 1 or self.max_extracted_text_chars > DEFAULT_MAX_EXTRACTED_TEXT_CHARS:
            raise ConfigurationError(
                f"MAX_EXTRACTED_TEXT_CHARS must be between 1 and {DEFAULT_MAX_EXTRACTED_TEXT_CHARS}."
            )
        if self.max_chunks_per_document < 1 or self.max_chunks_per_document > MAX_DB_CHUNKS_PER_DOCUMENT:
            raise ConfigurationError(
                f"MAX_CHUNKS_PER_DOCUMENT must be between 1 and {MAX_DB_CHUNKS_PER_DOCUMENT}."
            )
        if self.max_chunk_chars < 100 or self.max_chunk_chars > 20_000:
            raise ConfigurationError("MAX_CHUNK_CHARS must be between 100 and 20,000.")
        if self.chunk_batch_size < 1 or self.chunk_batch_size > 500:
            raise ConfigurationError("CHUNK_BATCH_SIZE must be between 1 and 500.")
        if self.max_filename_length < 1 or self.max_filename_length > MAX_FILENAME_LENGTH:
            raise ConfigurationError(f"max_filename_length must be between 1 and {MAX_FILENAME_LENGTH}.")


def _parse_int_env(name: str, default: int) -> int:
    raw = _get_trimmed_env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid {name}: must be an integer.") from exc


def _parse_float_env(name: str, default: float) -> float:
    raw = _get_trimmed_env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid {name}: must be a number.") from exc


def load_resource_limits_config(
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    *,
    load_env: bool = True,
    override: bool = False,
) -> ResourceLimitsConfig:
    """Load and validate centralized resource limits for document ingestion."""
    if load_env and env_path is not None:
        load_dotenv(dotenv_path=Path(env_path), override=override)

    upload_mb = _parse_float_env("MAX_UPLOAD_SIZE_MB", DEFAULT_MAX_UPLOAD_SIZE_MB)
    if upload_mb <= 0:
        raise ConfigurationError("Invalid MAX_UPLOAD_SIZE_MB: must be greater than 0.")
    max_upload_bytes = int(upload_mb * 1024 * 1024)

    txt_mb_raw = _get_trimmed_env("MAX_TXT_SIZE_MB")
    if txt_mb_raw:
        txt_mb = _parse_float_env("MAX_TXT_SIZE_MB", upload_mb)
        if txt_mb <= 0:
            raise ConfigurationError("Invalid MAX_TXT_SIZE_MB: must be greater than 0.")
        max_txt_bytes = int(txt_mb * 1024 * 1024)
    else:
        max_txt_bytes = max_upload_bytes

    return ResourceLimitsConfig(
        max_upload_size_bytes=max_upload_bytes,
        max_txt_size_bytes=max_txt_bytes,
        max_pdf_pages=_parse_int_env("MAX_PDF_PAGES", DEFAULT_MAX_PDF_PAGES),
        max_extracted_text_chars=_parse_int_env(
            "MAX_EXTRACTED_TEXT_CHARS", DEFAULT_MAX_EXTRACTED_TEXT_CHARS
        ),
        max_chunks_per_document=_parse_int_env(
            "MAX_CHUNKS_PER_DOCUMENT", DEFAULT_MAX_CHUNKS_PER_DOCUMENT
        ),
        max_chunk_chars=_parse_int_env("MAX_CHUNK_CHARS", DEFAULT_MAX_CHUNK_CHARS),
        chunk_batch_size=_parse_int_env("CHUNK_BATCH_SIZE", DEFAULT_CHUNK_BATCH_SIZE),
    )


def validate_startup_config(
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    *,
    load_env: bool = True,
    override: bool = False,
) -> dict[str, Any]:
    """Validate core runtime configuration at startup without exposing secrets."""
    auth_cfg = load_supabase_auth_config(env_path=env_path, load_env=load_env, override=override)
    limits = load_resource_limits_config(env_path=env_path, load_env=False)

    raw_top_k = _parse_int_env("RETRIEVAL_TOP_K", 3)
    if raw_top_k < 1 or raw_top_k > 10:
        raise ConfigurationError("Invalid RETRIEVAL_TOP_K: must be between 1 and 10.")

    raw_thresh = _parse_float_env("RETRIEVAL_SIMILARITY_THRESHOLD", 0.35)
    if raw_thresh < 0.0 or raw_thresh > 1.0:
        raise ConfigurationError("Invalid RETRIEVAL_SIMILARITY_THRESHOLD: must be between 0.0 and 1.0.")

    ollama_url = (_get_trimmed_env("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
    parsed_ollama = urlparse(ollama_url)
    if parsed_ollama.scheme not in {"http", "https"} or not parsed_ollama.netloc:
        raise ConfigurationError("Invalid OLLAMA_BASE_URL: must be a valid http:// or https:// URL.")
    ollama_model = _get_trimmed_env("OLLAMA_MODEL") or "qwen2.5:1.5b"

    return {
        "app_env": _get_trimmed_env("APP_ENV") or "development",
        "supabase_configured": bool(auth_cfg.supabase_url and auth_cfg.anon_key),
        "ollama_base_url": ollama_url,
        "ollama_model": ollama_model,
        "max_upload_mb": round(limits.max_upload_size_bytes / (1024 * 1024), 2),
        "retrieval_top_k": raw_top_k,
        "retrieval_threshold": raw_thresh,
    }
