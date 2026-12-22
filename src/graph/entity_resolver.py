"""Deterministic tenant-scoped entity resolution and stable graph ID generators."""

from __future__ import annotations

import hashlib
import re

from src.graph.graph_models import (
    ChunkExtractionResult,
    ResolvedClaim,
    ResolvedEntity,
    ResolvedRelationship,
)

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_TRIM_RE = re.compile(r"^[\"'`()\[\]{}.,;:!?]+|[\"'`()\[\]{}.,;:!?]+$")


def normalize_entity_name(raw_name: str) -> str:
    """Normalize an entity label for deterministic deduplication inside ONE user tenant."""
    compact = _WHITESPACE_RE.sub(" ", raw_name.strip().lower())
    cleaned = _PUNCT_TRIM_RE.sub("", compact).strip()
    return cleaned or compact


def make_chunk_id(document_id: str, chunk_index: int) -> str:
    """Build deterministic Chunk node ID scoped to PostgreSQL document UUID + index."""
    return f"{document_id.strip()}:{int(chunk_index)}"


def make_entity_id(user_id: str, entity_type: str, normalized_name: str) -> str:
    """Build tenant-scoped entity ID so identical names across users NEVER merge."""
    payload = f"{user_id.strip()}|{entity_type.strip().upper()}|{normalized_name}"
    return "ent_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def make_relationship_id(
    user_id: str,
    source_entity_id: str,
    rel_type: str,
    target_entity_id: str,
    source_chunk_id: str,
) -> str:
    """Build idempotent relationship ID scoped to user, endpoints, type, and provenance chunk."""
    payload = f"{user_id.strip()}|{source_entity_id}|{rel_type}|{target_entity_id}|{source_chunk_id}"
    return "rel_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def make_claim_id(user_id: str, document_id: str, chunk_id: str, claim_text: str) -> str:
    """Build idempotent claim ID scoped to user, document, chunk, and normalized claim text."""
    norm = _WHITESPACE_RE.sub(" ", claim_text.strip().lower())
    payload = f"{user_id.strip()}|{document_id.strip()}|{chunk_id}|{norm}"
    return "clm_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def resolve_extraction_for_chunk(
    *,
    user_id: str,
    document_id: str,
    chunk_id: str,
    extraction: ChunkExtractionResult,
    extraction_version: str,
) -> tuple[list[ResolvedEntity], list[ResolvedRelationship], list[ResolvedClaim]]:
    """Resolve and deduplicate entities, relationships, and claims strictly for one user."""
    uid = user_id.strip()
    doc_id = document_id.strip()
    if not uid or not doc_id or not chunk_id:
        raise ValueError("user_id, document_id, and chunk_id are required for entity resolution.")

    entities_by_id: dict[str, ResolvedEntity] = {}
    name_to_entity: dict[str, ResolvedEntity] = {}

    for ent in extraction.entities:
        norm = normalize_entity_name(ent.name)
        if len(norm) < 2:
            continue
        ent_id = make_entity_id(uid, ent.type, norm)
        resolved = entities_by_id.get(ent_id)
        if resolved is None:
            resolved = ResolvedEntity(
                entity_id=ent_id,
                user_id=uid,
                canonical_name=ent.name.strip(),
                normalized_name=norm,
                entity_type=ent.type,
            )
            entities_by_id[ent_id] = resolved
        name_to_entity.setdefault(norm, resolved)

    rels_by_id: dict[str, ResolvedRelationship] = {}
    for rel in extraction.relationships:
        src_norm = normalize_entity_name(rel.source)
        tgt_norm = normalize_entity_name(rel.target)
        if not src_norm or not tgt_norm or src_norm == tgt_norm:
            continue
        src_ent = name_to_entity.get(src_norm)
        tgt_ent = name_to_entity.get(tgt_norm)
        if src_ent is None or tgt_ent is None:
            # Skip relationships referencing unverified/missing entities.
            continue
        rel_id = make_relationship_id(uid, src_ent.entity_id, rel.type, tgt_ent.entity_id, chunk_id)
        existing_rel = rels_by_id.get(rel_id)
        if existing_rel is None or rel.confidence > existing_rel.confidence:
            rels_by_id[rel_id] = ResolvedRelationship(
                relationship_id=rel_id,
                user_id=uid,
                source_entity_id=src_ent.entity_id,
                source_name=src_ent.canonical_name,
                target_entity_id=tgt_ent.entity_id,
                target_name=tgt_ent.canonical_name,
                relationship_type=rel.type,
                source_chunk_id=chunk_id,
                document_id=doc_id,
                confidence=round(float(rel.confidence), 3),
                extraction_version=extraction_version,
            )

    claims_by_id: dict[str, ResolvedClaim] = {}
    for clm in extraction.claims:
        cid = make_claim_id(uid, doc_id, chunk_id, clm.text)
        if cid not in claims_by_id:
            claims_by_id[cid] = ResolvedClaim(
                claim_id=cid,
                user_id=uid,
                document_id=doc_id,
                chunk_id=chunk_id,
                text=clm.text.strip(),
                confidence=round(float(clm.confidence), 3),
                extraction_version=extraction_version,
            )

    return list(entities_by_id.values()), list(rels_by_id.values()), list(claims_by_id.values())
