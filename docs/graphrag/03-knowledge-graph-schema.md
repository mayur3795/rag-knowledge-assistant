# Phase 12 — Knowledge Graph Schema

Implemented in `src/graph/graph_schema.py` and `src/graph/graph_models.py`.

## 1. Schema Diagram

```mermaid
erDiagram
    DOCUMENT ||--o{ CHUNK : HAS_CHUNK
    CHUNK ||--o| CHUNK : NEXT_CHUNK
    CHUNK }o--o{ ENTITY : MENTIONS
    ENTITY }o--o{ ENTITY : RELATES_TO
    CLAIM }o--|| CHUNK : SUPPORTED_BY

    DOCUMENT {
        string document_id UK
        string user_id
        string file_name
        string document_status
        string created_at
    }
    CHUNK {
        string chunk_id UK
        string user_id
        string document_id
        int chunk_index
        int page_number
        string source_reference
        bool graph_indexed
    }
    ENTITY {
        string entity_id UK
        string user_id
        string canonical_name
        string normalized_name
        string entity_type
    }
    CLAIM {
        string claim_id UK
        string user_id
        string document_id
        string chunk_id
        string text
        float confidence
    }
```

## 2. Node Types & Required Metadata

| Label | Unique Key | Tenant Property | Purpose |
|---|---|---|---|
| `:Document` | `document_id` (PostgreSQL UUID) | `user_id` | Mirrors owned PG document metadata for graph lifecycle |
| `:Chunk` | `chunk_id` (`<doc_id>:<chunk_index>`) | `user_id` | Anchors provenance back to exact PG chunk & page |
| `:Entity` | `entity_id` (`ent_` + SHA-256 of `user_id\|type\|norm_name`) | `user_id` | Tenant-scoped entity; **never** keyed by global display name |
| `:Claim` | `claim_id` (`clm_` + SHA-256 of `user_id\|doc_id\|chunk_id\|norm_text`) | `user_id` | Short chunk-grounded factual claim |

## 3. Relationship Types

- `(:Document)-[:HAS_CHUNK]->(:Chunk)` — structural document ownership
- `(:Chunk)-[:NEXT_CHUNK]->(:Chunk)` — sequential chunk order inside one document
- `(:Chunk)-[:MENTIONS]->(:Entity)` — entity provenance link (`user_id`, `document_id`)
- `(:Entity)-[:RELATES_TO]->(:Entity)` — static label carrying allowlisted `relationship_type` (`WORKS_AT`, `USES`, `CREATED_BY`, `DEPENDS_ON`, `LOCATED_IN`, `PART_OF`, `RELATED_TO`, `SUPPORTS`), `relationship_id`, `user_id`, `document_id`, `source_chunk_id`, `confidence`, `extraction_version`
- `(:Claim)-[:SUPPORTED_BY]->(:Chunk)` — explicit claim provenance

> **Why static `:RELATES_TO`?** Dynamic relationship labels from LLM output risk Cypher injection or schema sprawl. Storing the validated enum on `r.relationship_type` keeps every Cypher query static and parameterized.
