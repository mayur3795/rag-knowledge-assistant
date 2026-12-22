"""Deterministic validation and filtering for extracted knowledge graph relationships."""

from __future__ import annotations

import logging
import re

from src.graph.entity_resolver import normalize_entity_name
from src.graph.graph_models import (
    RELATIONSHIP_TYPES,
    ExtractedEntity,
    ExtractedRelationship,
)

logger = logging.getLogger(__name__)

_ALLOWED_REL_TYPES = frozenset(RELATIONSHIP_TYPES)
_WORD_RE = re.compile(r"[a-z0-9]+")

# Deterministic domain/range guards prevent small-LLM nonsense edges like TECHNOLOGY-[WORKS_AT]->TECHNOLOGY.
_REL_SOURCE_ALLOWLIST: dict[str, frozenset[str]] = {
    "WORKS_AT": frozenset({"PERSON"}),
}
_REL_TARGET_ALLOWLIST: dict[str, frozenset[str]] = {
    "WORKS_AT": frozenset({"ORGANIZATION"}),
    "LOCATED_IN": frozenset({"LOCATION"}),
}


def _extract_tokens(text: str) -> set[str]:
    return {tok for tok in _WORD_RE.findall(text.lower()) if len(tok) >= 2}


def is_text_grounded_in_chunk(candidate: str, chunk_text: str, *, min_token_overlap: float = 0.5) -> bool:
    """Verify an entity or claim overlaps meaningfully with the source chunk text."""
    norm_cand = normalize_entity_name(candidate)
    if not norm_cand or len(norm_cand) < 2:
        return False
    lowered_chunk = chunk_text.lower()
    if norm_cand in lowered_chunk:
        return True
    cand_tokens = _extract_tokens(norm_cand)
    if not cand_tokens:
        return False
    chunk_tokens = _extract_tokens(lowered_chunk)
    overlap = len(cand_tokens & chunk_tokens) / len(cand_tokens)
    return overlap >= min_token_overlap


def validate_relationships(
    relationships: list[ExtractedRelationship],
    entities: list[ExtractedEntity],
    chunk_text: str,
    *,
    min_confidence: float = 0.4,
    max_relationships: int = 20,
) -> list[ExtractedRelationship]:
    """Keep only allowlisted, non-self-loop, entity-backed, type-valid relationships."""
    valid_entity_types: dict[str, str] = {
        normalize_entity_name(ent.name): ent.type
        for ent in entities
        if is_text_grounded_in_chunk(ent.name, chunk_text)
    }

    accepted: list[ExtractedRelationship] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for rel in relationships:
        rel_type = rel.type.strip().upper()
        if rel_type not in _ALLOWED_REL_TYPES:
            continue
        src_norm = normalize_entity_name(rel.source)
        tgt_norm = normalize_entity_name(rel.target)
        if not src_norm or not tgt_norm or src_norm == tgt_norm:
            continue
        if src_norm not in valid_entity_types or tgt_norm not in valid_entity_types:
            continue
        allowed_src = _REL_SOURCE_ALLOWLIST.get(rel_type)
        if allowed_src is not None and valid_entity_types[src_norm] not in allowed_src:
            continue
        allowed_tgt = _REL_TARGET_ALLOWLIST.get(rel_type)
        if allowed_tgt is not None and valid_entity_types[tgt_norm] not in allowed_tgt:
            continue
        if rel.confidence < min_confidence or rel.confidence > 1.0:
            continue
        dedup_key = (src_norm, rel_type, tgt_norm)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        accepted.append(
            ExtractedRelationship(
                source=rel.source.strip(),
                target=rel.target.strip(),
                type=rel_type,
                confidence=round(float(rel.confidence), 3),
            )
        )
        if len(accepted) >= max_relationships:
            break

    return accepted
