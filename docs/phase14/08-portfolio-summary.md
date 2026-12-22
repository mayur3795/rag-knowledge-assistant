# Phase 14 — Portfolio Summary

- **Problem Solved:** Reliable, private, multi-user Q&A over uploaded PDF/TXT documents with multi-hop reasoning, verifiable citations, and zero paid API spend.
- **Why RAG + GraphRAG:** Vector RAG (`pgvector` HNSW) handles fast semantic recall; GraphRAG (Neo4j Community) adds explicit relationships, multi-hop chains, and cross-document bridges (`SHARES_ENTITY`).
- **Why PostgreSQL Remains Source of Truth:** ACID durability, native Row Level Security (`auth.uid()`), and safe rebuild/fallback when Neo4j is offline.
- **Multi-Tenancy:** 4-layer defense-in-depth (Supabase Auth + SHA-256 tenant `entity_id` + `$user_id` Cypher guards + mandatory PG RLS re-validation).
- **Optimizations Delivered:** Phase 11 LRU embedding cache (`3,013×` warm speedup), TTL session reuse (`3.0×` retrieval speedup), pre-aggregation pagination, Phase 13 1-shot extraction (`+0.294` Entity F1, `12×` Relationship F1), and anchored Cypher traversal (`-32.3%` `dbHits` @ 10K).
- **Measured Results:** `175/175` automated tests passing, Entity F1 `0.824`, Relationship F1 `0.349`, `100%` provenance grounding, `0` trap relationships accepted, Neo4j server `1–5 ms` (`6.76–45.81 ms` WSL2/Bolt overhead).
- **Known Limitations:** CPU-only `qwen2.5:1.5b` extraction latency (`18.34 s` med) and relationship recall (`0.317`), single-DB Neo4j Community RBAC limitation, and pending manual GitHub PAT revocation in `.git/config`.
