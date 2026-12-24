# Phase 13 — Technical Interview Preparation (32 Project-Grounded Q&As)

Every answer below references the actual implementation inside **Mini Knowledge AI — RAG Assistant**.

### RAG Architecture & Embeddings
1. **Why use RAG instead of fine-tuning?** Private user documents change constantly and require strict per-user isolation. RAG retrieves authorized chunks at query time with exact citations (`[S1]`, page, chunk) without retraining weights or risking cross-tenant memorization.
2. **Which embedding model do you use and why?** `sentence-transformers/all-MiniLM-L6-v2` (384-d, CPU-only, ₹0). It fits comfortably in 16 GB RAM, encodes queries in `~6–10 ms` warm, and pairs efficiently with `pgvector` HNSW.
3. **Why normalize query embeddings and cache them?** Cosine similarity compares vector direction; unit-normalizing enables fast cosine distance (`vector_cosine_ops`). Phase 11's bounded thread-safe LRU cache (`256` entries) reduced repeated query embedding latency from `9.64 ms` to `0.0032 ms`.
4. **How do you handle `no_context` questions?** If neither `pgvector` nor graph traversal returns chunks meeting threshold (`0.35`), `RagService` short-circuits immediately (`0 ms` LLM) and returns `INSUFFICIENT_CONTEXT_ANSWER`. Also, Phase 13 fixed `extract_query_terms()` (`min_len=3`) so `"on"` never falsely matches `"orion"`.

### `pgvector` & HNSW
5. **Why PostgreSQL + `pgvector` instead of Pinecone or Weaviate?** Zero extra cost (₹0), ACID transactions alongside document metadata, and native Row Level Security (`auth.uid()`) so vector search cannot bypass tenant permissions.
6. **What is HNSW and why `hnsw.iterative_scan = strict_order`?** Hierarchical Navigable Small World is an approximate nearest-neighbor graph index. Under RLS filtering, a naive HNSW search can stop early before collecting `Top-K` authorized rows; `strict_order` continues scanning to return accurately ordered authorized matches.
7. **How did Phase 11 optimize `list_user_documents`?** By paginating documents (`LIMIT`/`OFFSET`) *before* counting chunks (`paged_docs` dropped to `2.35 ms` at 10K chunks, total RPC `109.7 ms` → `64.9 ms`).
8. **Why wasn't a result cache added for retrieval?** Security over speed: returning cached chunks without enforcing live RLS / `current_user_is_active()` risks leaking revoked or disabled-user data.

### Neo4j & Cypher
9. **Why add Neo4j alongside PostgreSQL?** PostgreSQL excels at ACID durability, RLS, and vector similarity; Neo4j is a derived graph store adding explicit entity relationships, 1–3 hop traversals, and cross-document bridge discovery.
10. **Why is PostgreSQL still the source of truth?** Neo4j Community Edition has a single default database without per-user RBAC or RLS. Storing authoritative text, embeddings, and ownership in PostgreSQL guarantees durability and lets us rebuild/drop Neo4j safely.
11. **What are your graph node labels and relationships?** Nodes: `:Document`, `:Chunk`, `:Entity`, `:Claim`. Relationships: `:HAS_CHUNK`, `:NEXT_CHUNK`, `:MENTIONS`, `:RELATES_TO` (static label carrying allowlisted `relationship_type`), and `:SUPPORTED_BY`.
12. **Why use static `:RELATES_TO` instead of dynamic LLM relationship labels?** Dynamic labels risk Cypher injection and uncontrolled schema growth. Putting validated enum strings on `r.relationship_type` keeps all Cypher queries static and parameterized.
13. **How do you prevent Cypher injection with variable-length paths?** Neo4j 5.x cannot parameterize hop bounds (`*1..$n`), so `_HOP_TRAVERSAL_CYPHER` maps validated ints `{1, 2, 3}` to three static query strings — zero user/LLM text is ever concatenated into Cypher.
14. **What did Cypher `PROFILE` reveal about `find_entities`?** `CONTAINS` substring matching forces `NodeByLabelScan` (`302` → `3,002` → `30,002` `dbHits` across `100` / `1K` / `10K` entities), though server time stayed `2–5 ms` while WSL2/Bolt round-trip dominated (`31–46 ms`).

### Entity & Relationship Extraction
15. **How do you stop the LLM from generating Cypher or hallucinating edges?** The LLM emits JSON inside strict `<chunk>` passive boundaries only. Pydantic validates allowlisted enums, `is_text_grounded_in_chunk()` verifies chunk text overlap, and deterministic Python builds parameterized Cypher.
16. **How do you resolve identical entity names across users?** `make_entity_id()` computes `ent_` + SHA-256 of `user_id | entity_type | normalized_name`. User A's `"Orion"` and User B's `"Orion"` never share a node or merge.
17. **Why was baseline `qwen2.5:1.5b` recall low (`0.333` entities, `0.125` rels)?** Zero few-shot examples, a tight default `max_tokens=300`, and combining entities + relationships + claims caused the 1.5B CPU model to emit only 1 prominent entity per chunk.
18. **Why wasn't precision dropped to boost recall?** Every extracted entity and relationship endpoint still passes `is_text_grounded_in_chunk()` and allowlist checks, so unsupported/hallucinated triples remain rejected (`FP = 0`).

### Hybrid Retrieval & Evidence Fusion
19. **How does Hybrid GraphRAG combine Vector and Graph evidence?** Runs `pgvector` HNSW search and bounded Cypher retrieval, re-validates every graph hit against PostgreSQL RLS, deduplicates by `(document_id, chunk_index)`, and gives dual-supported chunks a `+0.08` score boost (capped at `1.0`).
20. **How are cross-document bridges surfaced?** `find_cross_document_paths()` finds shared `:Entity` nodes mentioned in two distinct owned `:Document` nodes and emits `doc1 -[SHARES_ENTITY:Entity]-> doc2` (preserved during deduplication in Phase 13!).
21. **Do you use an LLM router to decide Vector vs. Graph?** No — calling a local CPU LLM just to route adds 10+ seconds of latency. Users choose `Vector RAG`, `Graph RAG`, or `Hybrid GraphRAG` explicitly in the sidebar, and query-term extraction is deterministic regex (`<0.1 ms`).

### Security, RLS & Multi-Tenancy
22. **How do you enforce multi-tenancy inside Neo4j Community Edition?** Four layers: (1) Supabase Auth + 60s TTL + disabled-user block, (2) tenant-scoped SHA-256 entity IDs, (3) `$user_id` checked on every node/relationship (`ALL(n IN nodes(p) ...)`), and (4) mandatory PostgreSQL RLS re-validation on every graph hit.
23. **What happens if a user deletes a document in PostgreSQL?** `IngestionService.delete_user_document()` deletes from PostgreSQL first, then removes matching `:RELATES_TO`, `:Claim`, `:Chunk`, and `:Document` nodes in Neo4j, and finally deletes **only orphaned `:Entity` nodes** with zero remaining references in that `user_id`.
24. **How do you prevent prompt injection?** `sanitize_untrusted_chunk()` strips instruction-override patterns, wraps text inside `<retrieved_documents>` / `<chunk>` / `<graph_relationships>` XML boundaries, and `RagService` checks `contains_system_leakage()` before returning answers.
25. **How do you prevent fabricated citations?** Regex extracts every `[S#]` tag and `.pdf`/`.txt` filename from the LLM answer and strips anything not present in the retrieved `source_map`.

### Docker, Ollama, Reliability & Testing
26. **How is Neo4j secured in Docker Compose?** Pinned `neo4j:5.26.2-community`, bound strictly to `127.0.0.1:7474/7687` (never public), password read from ignored `.env`, heap `256m–512m`, pagecache `256m`, `mem_limit: 1280m`.
27. **What happens when Neo4j goes down?** PG ingestion still returns `status="completed"` (`graph_status="failed"`), and retrieval automatically falls back to Vector RAG (`fallback_used=True`).
28. **How do you test resilience without corrupting real data?** Unit tests use mocks; live Neo4j verification/benchmarks use isolated tenant prefixes (`phase12_test_`, `phase12_acc_`, `phase12_bench_`) and clean up inside `finally:` blocks.
29. **What is the difference between Neo4j server time and client round-trip time?** On Windows Docker Desktop, Neo4j server execution (`result_available_after + result_consumed_after`) took `1–5 ms`, whereas WSL2/Bolt round-trip overhead took `31–46 ms` — reporting only server time would mislead reviewers.
30. **How did Phase 12/13 verify zero cost (₹0)?** Static scan confirmed `0` paid APIs/DBs/billing/LangChain/LlamaIndex/Redis; `create_llm_service()` defaults strictly to local `"ollama"` with zero automatic cloud fallback.
31. **What Git security finding did you discover and how do you handle it?** `.git/config` `remote.origin.url` contained an embedded plaintext GitHub PAT (never printed). No secrets exist in Git history. Correct remediation is manual PAT revocation on GitHub + switching `origin` to use Git Credential Manager.
32. **Would you call this production-ready as-is?** No — honestly classified **portfolio-ready with documented limitations**: CPU-only `qwen2.5:1.5b` extraction is slow (`~13 s`/chunk) with moderate recall, Neo4j Community lacks native RBAC, and async background graph indexing + a larger model (when hardware allows) would be the next production step.
