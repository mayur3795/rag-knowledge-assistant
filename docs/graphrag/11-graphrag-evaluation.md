# Phase 12 — Hybrid GraphRAG Evaluation & Limitations

## 1. Demo Multi-Hop Scenarios Verified (Synthetic Data)

1. **2-Hop Dependency Reasoning (`scripts/verify_neo4j_graphrag.py`):**
   - `Orion -[USES]-> pgvector -[DEPENDS_ON]-> PostgreSQL`
   - Verified path returned under `phase12_test_user_a` with provenance back to `orion_arch.pdf (Page 1, Chunk 0)`.
2. **Cross-Document Bridge Discovery:**
   - Entity `Orion` shared across `orion_arch.pdf` and `ops_runbook.pdf` surfaced `2` cross-document bridges strictly inside `user_id`.
3. **Tenant-Isolated Entity Collision:**
   - Both User A and User B stored an entity named `"Orion"`. Distinct SHA-256 `entity_id` hashes and `$user_id` filters prevented User A from ever seeing User B's `Project Obsidian`.
4. **Orphan-Only Graph Deletion:**
   - Deleting `DOC_A2` removed orphan `Northstar Labs` while keeping shared `Orion`, unrelated `pgvector`, and User B's graph intact.

## 2. Qualitative Comparison: Vector vs. Graph vs. Hybrid

- **Vector RAG** remains fastest and most reliable for general semantic Q&A and on Streamlit Community Cloud (where local Neo4j is absent).
- **Graph RAG** shines when documents contain crisp entities/relations and users ask connection/provenance questions, though small CPU-only `qwen2.5:1.5b` models have limited relation-extraction recall compared to larger models.
- **Hybrid GraphRAG** combines the safety of `pgvector` recall with multi-hop graph paths and automatically degrades to Vector RAG when Neo4j is offline.

## 3. Known Limitations

1. **CPU-only `qwen2.5:1.5b` extraction quality & speed:** Live sample took `47.2 s` and extracted 1 entity / 0 relationships / 1 claim. Stronger local models (if RAM allows) or background async indexing workers would improve extraction recall and upload UX.
2. **Streamlit Community Cloud:** Cannot host a local Neo4j Docker container; cloud demo gracefully hides Neo4j dependency and uses Vector RAG fallback automatically.
3. **Neo4j Community Edition:** Single default database (`neo4j`) without native per-user RBAC; multi-tenancy relies on application-layer `$user_id` filtering + SHA-256 tenant IDs + mandatory PostgreSQL RLS re-validation.
4. **Explorer SVG layout:** Zero-dependency inline circular SVG caps visual diagram at 24 nodes (full entity/edge lists shown in tables below).
