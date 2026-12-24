# Phase 12 — Relationship Extraction & Validation

Implemented in `src/graph/relationship_extractor.py`.

## 1. Allowed Relationship Types

`WORKS_AT`, `USES`, `CREATED_BY`, `DEPENDS_ON`, `LOCATED_IN`, `PART_OF`, `RELATED_TO`, `SUPPORTS`.

## 2. Validation Rules (Applied Before Any Neo4j Write)

1. **Allowlist check:** Unknown types are dropped by Pydantic `ExtractedRelationship`.
2. **Endpoint verification:** Both `source` and `target` must match **grounded** entities extracted from the same chunk.
3. **No self-loops:** Relationships where `normalize(source) == normalize(target)` are dropped.
4. **Confidence bounds:** Must lie in `[0.4, 1.0]` (default threshold in `validate_relationships()`).
5. **Deduplication:** Duplicate `(source_norm, rel_type, target_norm)` triples inside one chunk are collapsed.
6. **Provenance:** Every persisted edge carries `source_chunk_id`, `document_id`, `user_id`, `confidence`, and `extraction_version`.
7. **Deterministic Cypher:** Validated edges are persisted under static `:RELATES_TO` edges with `relationship_type` as a bound parameter `$item.relationship_type`.
