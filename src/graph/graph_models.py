"""Typed Pydantic & dataclass models for Phase 12 Hybrid GraphRAG."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ENTITY_TYPES: tuple[str, ...] = (
    "PERSON",
    "ORGANIZATION",
    "TECHNOLOGY",
    "PRODUCT",
    "LOCATION",
    "CONCEPT",
    "PROCESS",
    "EVENT",
)

RELATIONSHIP_TYPES: tuple[str, ...] = (
    "WORKS_AT",
    "USES",
    "CREATED_BY",
    "DEPENDS_ON",
    "LOCATED_IN",
    "PART_OF",
    "RELATED_TO",
    "SUPPORTS",
)

EntityType = Literal[
    "PERSON",
    "ORGANIZATION",
    "TECHNOLOGY",
    "PRODUCT",
    "LOCATION",
    "CONCEPT",
    "PROCESS",
    "EVENT",
]

RelationshipType = Literal[
    "WORKS_AT",
    "USES",
    "CREATED_BY",
    "DEPENDS_ON",
    "LOCATED_IN",
    "PART_OF",
    "RELATED_TO",
    "SUPPORTS",
]

RetrievalMode = Literal["vector", "graph", "hybrid"]

_ENTITY_TYPE_SET = frozenset(ENTITY_TYPES)
_REL_TYPE_SET = frozenset(RELATIONSHIP_TYPES)


class ExtractedEntity(BaseModel):
    """Schema-validated entity extracted from a single document chunk."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=120)
    type: str = Field(min_length=2, max_length=32)

    @field_validator("type")
    @classmethod
    def _validate_type(cls, value: str) -> str:
        upper = value.strip().upper().replace(" ", "_").replace("-", "_")
        aliases = {
            "ORG": "ORGANIZATION",
            "COMPANY": "ORGANIZATION",
            "TECH": "TECHNOLOGY",
            "FRAMEWORK": "TECHNOLOGY",
            "TOOL": "TECHNOLOGY",
            "PLACE": "LOCATION",
            "CITY": "LOCATION",
            "COUNTRY": "LOCATION",
            "WORKFLOW": "PROCESS",
            "METHOD": "PROCESS",
        }
        normalized = aliases.get(upper, upper)
        if normalized not in _ENTITY_TYPE_SET:
            raise ValueError(f"Unsupported entity type: {value!r}")
        return normalized


class ExtractedRelationship(BaseModel):
    """Schema-validated directed relationship extracted from a single chunk."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    source: str = Field(min_length=2, max_length=120)
    target: str = Field(min_length=2, max_length=120)
    type: str = Field(min_length=2, max_length=32)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)

    @field_validator("type")
    @classmethod
    def _validate_rel_type(cls, value: str) -> str:
        upper = value.strip().upper().replace(" ", "_").replace("-", "_")
        if upper not in _REL_TYPE_SET:
            raise ValueError(f"Unsupported relationship type: {value!r}")
        return upper


class ExtractedClaim(BaseModel):
    """Short factual claim supported explicitly by the source chunk."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    text: str = Field(min_length=8, max_length=360)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


class ChunkExtractionResult(BaseModel):
    """Validated bundle returned after extracting entities, relationships, and claims."""

    model_config = ConfigDict(extra="ignore")

    entities: list[ExtractedEntity] = Field(default_factory=list)
    relationships: list[ExtractedRelationship] = Field(default_factory=list)
    claims: list[ExtractedClaim] = Field(default_factory=list)


@dataclass(frozen=True)
class ResolvedEntity:
    """Tenant-scoped resolved entity ready for parameterized Neo4j persistence."""

    entity_id: str
    user_id: str
    canonical_name: str
    normalized_name: str
    entity_type: str


@dataclass(frozen=True)
class ResolvedRelationship:
    """Tenant-scoped directed relationship with chunk provenance."""

    relationship_id: str
    user_id: str
    source_entity_id: str
    source_name: str
    target_entity_id: str
    target_name: str
    relationship_type: str
    source_chunk_id: str
    document_id: str
    confidence: float
    extraction_version: str


@dataclass(frozen=True)
class ResolvedClaim:
    """Tenant-scoped claim backed by a verified chunk."""

    claim_id: str
    user_id: str
    document_id: str
    chunk_id: str
    text: str
    confidence: float
    extraction_version: str


@dataclass(frozen=True)
class GraphEvidence:
    """Provenance-rich graph evidence returned by Cypher traversal queries."""

    user_id: str
    document_id: str
    file_name: str
    chunk_id: str
    chunk_index: int
    page_number: int | None
    source_reference: str
    entity_names: list[str] = field(default_factory=list)
    relationship_path: str = ""
    relationship_type: str = ""
    hop_count: int = 1
    confidence: float = 0.75
    claim_text: str | None = None
    score: float = 0.6


@dataclass(frozen=True)
class GraphIngestionSummary:
    """Status summary for a document's derived Neo4j graph indexing pass."""

    document_id: str
    status: Literal["completed", "partial", "skipped", "failed"]
    chunks_indexed: int = 0
    entities_upserted: int = 0
    relationships_upserted: int = 0
    claims_upserted: int = 0
    extraction_failures: int = 0
    duration_seconds: float = 0.0
    error_message: str | None = None


@dataclass(frozen=True)
class GraphHealthStatus:
    """Read-only Neo4j connectivity and schema readiness summary."""

    enabled: bool
    available: bool
    uri: str
    database: str
    detail: str
    node_count: int | None = None
    relationship_count: int | None = None


@dataclass(frozen=True)
class GraphExplorerPayload:
    """User-scoped graph visualization payload for Streamlit Graph Explorer."""

    nodes: list[dict[str, Any]] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)
    entity_types: list[str] = field(default_factory=list)
