"""Read-only Neo4j Community health probe (never exposes credentials)."""

from __future__ import annotations

from src.graph.graph_models import GraphHealthStatus
from src.graph.graph_repository import GraphRepository
from src.graph.neo4j_client import Neo4jClient


def check_graph_health(client: Neo4jClient | None) -> GraphHealthStatus:
    """Inspect Neo4j availability and graph counts without leaking secrets."""
    if client is None:
        return GraphHealthStatus(
            enabled=False,
            available=False,
            uri="",
            database="",
            detail="GraphRAG client not configured.",
        )
    cfg = client.config
    if not cfg.enabled:
        return GraphHealthStatus(
            enabled=False,
            available=False,
            uri=cfg.uri,
            database=cfg.database,
            detail="Disabled via GRAPH_RAG_ENABLED=false.",
        )
    if not cfg.password:
        return GraphHealthStatus(
            enabled=True,
            available=False,
            uri=cfg.uri,
            database=cfg.database,
            detail="NEO4J_PASSWORD not set; Vector RAG fallback active.",
        )
    try:
        client.verify_connectivity()
        repo = GraphRepository(client)
        node_count, rel_count = repo.count_total_graph()
        return GraphHealthStatus(
            enabled=True,
            available=True,
            uri=cfg.uri,
            database=cfg.database,
            detail=f"Connected ({node_count} nodes, {rel_count} rels)",
            node_count=node_count,
            relationship_count=rel_count,
        )
    except Exception as exc:  # noqa: BLE001
        return GraphHealthStatus(
            enabled=True,
            available=False,
            uri=cfg.uri,
            database=cfg.database,
            detail=f"Unavailable ({type(exc).__name__}); Vector RAG fallback active.",
        )
