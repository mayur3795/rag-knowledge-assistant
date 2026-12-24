"""Ownership-scoped Neo4j document graph deletion service."""

from __future__ import annotations

import logging

from src.graph.graph_repository import GraphRepository

logger = logging.getLogger(__name__)


class GraphDeletionService:
    """Safely removes one user's document subtree and orphan entities from Neo4j."""

    def __init__(self, repository: GraphRepository) -> None:
        self.repository = repository

    def delete_document(self, *, user_id: str, document_id: str) -> dict[str, int] | None:
        """Delete derived graph nodes for an owned document; never crashes PG deletion."""
        uid = user_id.strip()
        doc_id = document_id.strip()
        if not uid or not doc_id:
            raise ValueError("user_id and document_id are required for graph deletion.")
        try:
            summary = self.repository.delete_document_graph(user_id=uid, document_id=doc_id)
            logger.info(
                "Graph document deleted [user_id=%s doc_id=%s docs=%d chunks=%d rels=%d claims=%d orphan_entities=%d].",
                uid,
                doc_id,
                summary.get("documents", 0),
                summary.get("chunks", 0),
                summary.get("relationships", 0),
                summary.get("claims", 0),
                summary.get("entities", 0),
            )
            return summary
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Graph cleanup skipped/failed [user_id=%s doc_id=%s type=%s].",
                uid,
                doc_id,
                type(exc).__name__,
            )
            return None
