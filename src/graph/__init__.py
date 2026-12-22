"""Phase 12 Hybrid GraphRAG package (PEP 562 lazy exports)."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ENTITY_TYPES",
    "RELATIONSHIP_TYPES",
    "ChunkExtractionResult",
    "GraphConfig",
    "GraphConnectionError",
    "GraphDeletionService",
    "GraphEvidence",
    "GraphExplorerPayload",
    "GraphHealthStatus",
    "GraphIngestionService",
    "GraphIngestionSummary",
    "GraphQueryError",
    "GraphRepository",
    "GraphRetrievalService",
    "Neo4jClient",
    "OllamaEntityExtractor",
    "RetrievalMode",
    "check_graph_health",
    "ensure_graph_schema",
]

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "ENTITY_TYPES": ("src.graph.graph_models", "ENTITY_TYPES"),
    "RELATIONSHIP_TYPES": ("src.graph.graph_models", "RELATIONSHIP_TYPES"),
    "ChunkExtractionResult": ("src.graph.graph_models", "ChunkExtractionResult"),
    "GraphEvidence": ("src.graph.graph_models", "GraphEvidence"),
    "GraphExplorerPayload": ("src.graph.graph_models", "GraphExplorerPayload"),
    "GraphHealthStatus": ("src.graph.graph_models", "GraphHealthStatus"),
    "GraphIngestionSummary": ("src.graph.graph_models", "GraphIngestionSummary"),
    "RetrievalMode": ("src.graph.graph_models", "RetrievalMode"),
    "GraphConfig": ("src.graph.graph_config", "GraphConfig"),
    "Neo4jClient": ("src.graph.neo4j_client", "Neo4jClient"),
    "GraphConnectionError": ("src.graph.neo4j_client", "GraphConnectionError"),
    "GraphQueryError": ("src.graph.neo4j_client", "GraphQueryError"),
    "ensure_graph_schema": ("src.graph.graph_schema", "ensure_graph_schema"),
    "GraphRepository": ("src.graph.graph_repository", "GraphRepository"),
    "OllamaEntityExtractor": ("src.graph.entity_extractor", "OllamaEntityExtractor"),
    "GraphIngestionService": ("src.graph.graph_ingestion_service", "GraphIngestionService"),
    "GraphDeletionService": ("src.graph.graph_deletion_service", "GraphDeletionService"),
    "GraphRetrievalService": ("src.graph.graph_retrieval_service", "GraphRetrievalService"),
    "check_graph_health": ("src.graph.graph_health", "check_graph_health"),
}


def __getattr__(name: str) -> Any:
    target = _EXPORT_MAP.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = __import__(module_name, fromlist=[attr_name])
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
