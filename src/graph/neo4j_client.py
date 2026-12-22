"""Official Neo4j Python driver wrapper with pooling, timeouts, and safe errors."""

from __future__ import annotations

import logging
import threading
from typing import Any

from src.exceptions import DatabaseConnectionError, DatabaseError, generate_correlation_id
from src.graph.graph_config import GraphConfig

logger = logging.getLogger(__name__)


class GraphConnectionError(DatabaseConnectionError):
    """Raised when connecting to Neo4j Community Edition fails."""


class GraphQueryError(DatabaseError):
    """Raised when executing a parameterized Cypher query fails."""


class Neo4jClient:
    """Thread-safe lazy singleton-friendly Neo4j Bolt driver wrapper."""

    def __init__(self, config: GraphConfig | None = None) -> None:
        self.config = config or GraphConfig.from_env()
        self._driver: Any | None = None
        self._lock = threading.RLock()

    def _get_driver(self) -> Any:
        if not self.config.enabled:
            raise GraphConnectionError(
                "GraphRAG is disabled via GRAPH_RAG_ENABLED=false.",
                operation="neo4j_connect",
            )
        if not self.config.password:
            raise GraphConnectionError(
                "NEO4J_PASSWORD is not configured.",
                operation="neo4j_connect",
            )
        with self._lock:
            if self._driver is not None:
                return self._driver
            try:
                from neo4j import GraphDatabase

                self._driver = GraphDatabase.driver(
                    self.config.uri,
                    auth=(self.config.user, self.config.password),
                    connection_timeout=self.config.timeout_seconds,
                    max_transaction_retry_time=min(5.0, self.config.timeout_seconds),
                    max_connection_pool_size=10,
                )
                return self._driver
            except Exception as exc:  # noqa: BLE001
                cid = generate_correlation_id()
                logger.warning("Neo4j driver init failed [cid=%s type=%s].", cid, type(exc).__name__)
                raise GraphConnectionError(
                    f"Unable to initialize Neo4j connection ({type(exc).__name__}).",
                    operation="neo4j_connect",
                    correlation_id=cid,
                    retryable=True,
                ) from None

    def verify_connectivity(self) -> bool:
        """Verify Bolt connectivity and authentication without printing credentials."""
        driver = self._get_driver()
        try:
            driver.verify_connectivity()
            return True
        except Exception as exc:  # noqa: BLE001
            cid = generate_correlation_id()
            logger.warning("Neo4j connectivity check failed [cid=%s type=%s].", cid, type(exc).__name__)
            raise GraphConnectionError(
                f"Cannot reach Neo4j at {self.config.uri} ({type(exc).__name__}).",
                operation="neo4j_verify",
                correlation_id=cid,
                retryable=True,
            ) from None

    def execute_read(self, cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Execute a parameterized read transaction and return plain record dictionaries."""
        driver = self._get_driver()
        parameters = params or {}

        def _work(tx: Any) -> list[dict[str, Any]]:
            result = tx.run(cypher, parameters)
            return [dict(record) for record in result]

        try:
            with driver.session(database=self.config.database) as session:
                return session.execute_read(_work)
        except Exception as exc:  # noqa: BLE001
            cid = generate_correlation_id()
            logger.warning("Neo4j read failed [cid=%s type=%s].", cid, type(exc).__name__)
            raise GraphQueryError(
                f"Graph read query failed ({type(exc).__name__}).",
                operation="neo4j_read",
                correlation_id=cid,
                retryable="ServiceUnavailable" in type(exc).__name__,
            ) from None

    def execute_write(self, cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Execute a parameterized write transaction and return plain record dictionaries."""
        driver = self._get_driver()
        parameters = params or {}

        def _work(tx: Any) -> list[dict[str, Any]]:
            result = tx.run(cypher, parameters)
            return [dict(record) for record in result]

        try:
            with driver.session(database=self.config.database) as session:
                return session.execute_write(_work)
        except Exception as exc:  # noqa: BLE001
            cid = generate_correlation_id()
            logger.warning("Neo4j write failed [cid=%s type=%s].", cid, type(exc).__name__)
            raise GraphQueryError(
                f"Graph write query failed ({type(exc).__name__}).",
                operation="neo4j_write",
                correlation_id=cid,
                retryable="ServiceUnavailable" in type(exc).__name__,
            ) from None

    def close(self) -> None:
        """Close the Neo4j driver pool cleanly."""
        with self._lock:
            if self._driver is not None:
                try:
                    self._driver.close()
                finally:
                    self._driver = None
