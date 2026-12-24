"""Idempotent Neo4j 5.x knowledge graph constraints and tenant-scoped indexes."""

from __future__ import annotations

import logging

from src.graph.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)

# Every unique constraint uses deterministic tenant-scoped IDs (NEVER display names!).
SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE CONSTRAINT doc_id_unique IF NOT EXISTS FOR (d:Document) REQUIRE d.document_id IS UNIQUE",
    "CREATE CONSTRAINT chunk_id_unique IF NOT EXISTS FOR (c:Chunk) REQUIRE c.chunk_id IS UNIQUE",
    "CREATE CONSTRAINT entity_id_unique IF NOT EXISTS FOR (e:Entity) REQUIRE e.entity_id IS UNIQUE",
    "CREATE CONSTRAINT claim_id_unique IF NOT EXISTS FOR (cl:Claim) REQUIRE cl.claim_id IS UNIQUE",
    "CREATE INDEX doc_user_idx IF NOT EXISTS FOR (d:Document) ON (d.user_id, d.document_id)",
    "CREATE INDEX chunk_user_doc_idx IF NOT EXISTS FOR (c:Chunk) ON (c.user_id, c.document_id, c.chunk_index)",
    "CREATE INDEX entity_user_norm_idx IF NOT EXISTS FOR (e:Entity) ON (e.user_id, e.normalized_name)",
    "CREATE INDEX entity_user_type_idx IF NOT EXISTS FOR (e:Entity) ON (e.user_id, e.entity_type)",
    "CREATE INDEX claim_user_doc_idx IF NOT EXISTS FOR (cl:Claim) ON (cl.user_id, cl.document_id)",
)


def ensure_graph_schema(client: Neo4jClient) -> int:
    """Apply all Neo4j constraints and indexes idempotently. Returns statement count."""
    for statement in SCHEMA_STATEMENTS:
        client.execute_write(statement)
    logger.info("Applied %d Neo4j schema constraints/indexes idempotently.", len(SCHEMA_STATEMENTS))
    return len(SCHEMA_STATEMENTS)
