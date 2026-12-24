"""Configuration loader and validator for local Neo4j Community GraphRAG."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

from src.config import DEFAULT_ENV_PATH, ConfigurationError

DEFAULT_NEO4J_URI = "bolt://127.0.0.1:7687"
DEFAULT_NEO4J_USER = "neo4j"
DEFAULT_NEO4J_DATABASE = "neo4j"
DEFAULT_NEO4J_TIMEOUT_SECONDS = 10.0
DEFAULT_NEO4J_MAX_HOPS = 3
DEFAULT_NEO4J_MAX_RESULTS = 20
DEFAULT_EXTRACTION_VERSION = "ollama-qwen2.5-1.5b-v1"

ALLOWED_NEO4J_SCHEMES: frozenset[str] = frozenset({"bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc"})


@dataclass(frozen=True)
class GraphConfig:
    """Validated Neo4j connection and traversal safety configuration."""

    enabled: bool = True
    uri: str = DEFAULT_NEO4J_URI
    user: str = DEFAULT_NEO4J_USER
    password: str = field(default="", repr=False)
    database: str = DEFAULT_NEO4J_DATABASE
    timeout_seconds: float = DEFAULT_NEO4J_TIMEOUT_SECONDS
    max_hops: int = DEFAULT_NEO4J_MAX_HOPS
    max_results: int = DEFAULT_NEO4J_MAX_RESULTS
    extraction_version: str = DEFAULT_EXTRACTION_VERSION

    def __str__(self) -> str:
        return (
            f"GraphConfig(enabled={self.enabled}, uri={self.uri!r}, user={self.user!r}, "
            f"password='***', database={self.database!r}, max_hops={self.max_hops}, "
            f"max_results={self.max_results})"
        )

    def __post_init__(self) -> None:
        cleaned_uri = self.uri.strip()
        parsed = urlparse(cleaned_uri)
        if parsed.scheme not in ALLOWED_NEO4J_SCHEMES or not parsed.netloc:
            raise ConfigurationError(
                f"Invalid NEO4J_URI scheme/host: {cleaned_uri!r}. Use bolt://127.0.0.1:7687."
            )
        object.__setattr__(self, "uri", cleaned_uri)
        if self.timeout_seconds <= 0 or self.timeout_seconds > 60:
            raise ConfigurationError("NEO4J_TIMEOUT_SECONDS must be between 0 and 60.")
        if self.max_hops < 1 or self.max_hops > 3:
            raise ConfigurationError("NEO4J_MAX_HOPS must be between 1 and 3.")
        if self.max_results < 1 or self.max_results > 50:
            raise ConfigurationError("NEO4J_MAX_RESULTS must be between 1 and 50.")

    @classmethod
    def from_env(cls, env_path: str | Path | None = DEFAULT_ENV_PATH, *, load_env: bool = True) -> GraphConfig:
        """Load Neo4j settings from environment/.env with safe local defaults."""
        if load_env and env_path is not None:
            load_dotenv(dotenv_path=Path(env_path), override=False)

        raw_enabled = os.getenv("GRAPH_RAG_ENABLED", "true").strip().lower()
        enabled = raw_enabled in {"1", "true", "yes", "on"}
        uri = os.getenv("NEO4J_URI", DEFAULT_NEO4J_URI).strip() or DEFAULT_NEO4J_URI
        user = os.getenv("NEO4J_USER", DEFAULT_NEO4J_USER).strip() or DEFAULT_NEO4J_USER
        password = os.getenv("NEO4J_PASSWORD", "")
        database = os.getenv("NEO4J_DATABASE", DEFAULT_NEO4J_DATABASE).strip() or DEFAULT_NEO4J_DATABASE

        raw_timeout = os.getenv("NEO4J_TIMEOUT_SECONDS", "").strip()
        timeout = float(raw_timeout) if raw_timeout else DEFAULT_NEO4J_TIMEOUT_SECONDS

        raw_hops = os.getenv("NEO4J_MAX_HOPS", "").strip()
        max_hops = int(raw_hops) if raw_hops else DEFAULT_NEO4J_MAX_HOPS

        raw_results = os.getenv("NEO4J_MAX_RESULTS", "").strip()
        max_results = int(raw_results) if raw_results else DEFAULT_NEO4J_MAX_RESULTS

        extraction_version = (
            os.getenv("GRAPH_EXTRACTION_VERSION", DEFAULT_EXTRACTION_VERSION).strip()
            or DEFAULT_EXTRACTION_VERSION
        )

        return cls(
            enabled=enabled,
            uri=uri,
            user=user,
            password=password,
            database=database,
            timeout_seconds=timeout,
            max_hops=max_hops,
            max_results=max_results,
            extraction_version=extraction_version,
        )
