# Phase 12 — Graph Retrieval with Parameterized Cypher

Implemented in `src/graph/graph_retrieval_service.py` and `src/graph/graph_repository.py`.

## 1. Retrieval Flow

```mermaid
flowchart TD
    Q[User Question] --> T[Deterministic Query Term Extraction<br/>Zero extra LLM routing call]
    T --> F[find_entities<br/>Tenant-scoped CONTAINS match]
    F --> H[Bounded Multi-Hop Traversal<br/>Static allowlist: 1, 2, or 3 hops]
    F --> M[Direct :MENTIONS + :Claim lookup]
    F --> X[Cross-Document Bridge Lookup<br/>Shared entities across owned docs]
    H --> D[Filter strictly by caller user_id]
    M --> D
    X --> D
    D --> PG{PostgreSQL RLS<br/>Ownership Re-Validation}
    PG -- Verified --> OUT[Provenance-Rich GraphEvidence<br/>+ Authoritative PG Chunk Text]
    PG -- Missing/Unauthorized --> DROP[Dropped Silently]
```

## 2. Static Allowlist Multi-Hop Queries

Neo4j 5.x does not allow parameterized variable-length hop bounds. To avoid string interpolation of any variable into Cypher, `_HOP_TRAVERSAL_CYPHER` maps validated integers (`1`, `2`, `3`) to three static query strings. Every path checks:

- `start.user_id = $user_id` and `neighbor.user_id = $user_id`
- `ALL(n IN nodes(p) WHERE n.user_id = $user_id)`
- `ALL(rel IN relationships(p) WHERE rel.user_id = $user_id)`
- `LIMIT $limit` (capped at 50)

## 3. Scoring

`score = clamp(0.85 * confidence - 0.08 * (hop_count - 1), 0.35, 0.95)`

Shorter, higher-confidence paths rank above longer, noisier hops.
