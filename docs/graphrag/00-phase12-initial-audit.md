# Phase 12 Initial Audit — Advanced Hybrid GraphRAG

**Project:** Mini Knowledge AI – RAG Assistant  
**Branch:** `feature/phase-12-hybrid-graphrag` (branched cleanly from `main` commit `59ff9bc`; **zero commits/pushes**)  
**Audit Date:** 2026-12-22  
**Cost Policy:** Strict `₹0` (Neo4j Community Edition via local Docker, local Ollama `qwen2.5:1.5b`, existing `all-MiniLM-L6-v2` embeddings, existing Supabase Free PostgreSQL as source of truth)

---

## 1. Environment & Runtime Inventory

| Component | Measured Status | Notes |
| --- | --- | --- |
| **OS / Hardware** | Windows 11, Intel Core 5 210H, 16 GB RAM (CPU-only) | `7.55 GiB` RAM assigned to Docker/WSL2, `12` CPUs |
| **Python & Venv** | `Python 3.12.10` (`.venv`) | `pydantic` already installed; `neo4j==5.28.8` installed in Phase 12 |
| **Docker Engine / Compose** | `Docker 29.6.1`, `Compose v5.1.4` | Clean state; no existing Neo4j container or compose file |
| **Local Ollama** | `0.40.24`, model `qwen2.5:1.5b` (`986 MB`) | Already pulled and ready locally |
| **Supabase PostgreSQL** | `PostgreSQL 17.12` + `pgvector 0.8.2` | Migrations `001`–`005` live; RLS enforced |
| **Git State** | `feature/phase-12-hybrid-graphrag` at `59ff9bc` | Clean working tree prior to Phase 12 |

---

## 2. Phase 10 / 11 & Recent Work Status

- **Phase 10:** Demo corpus (`demo/`), Mermaid docs, UI/RAG hardening completed.
- **Phase 11 (`78f7c0f`):** Implemented session validation TTL reuse (`60s` + token fingerprint), pre-limit `list_user_documents` pagination + `idx_documents_user_dedup` (dropped redundant `idx_documents_user_id`), query embedding LRU cache (`maxsize=256`, `0.0032 ms` hit), and split `match_document_chunks` SQL with late row lookup.
- **Cloud Demo & UX (`19bf720` → `59ff9bc`):** Optional Groq/Gemini free-tier LLM adapters (Ollama remains local default), `.streamlit/config.toml` dark indigo theme, multi-file batch upload with auto-clear, ChatGPT-style `New Chat` + per-user history, clickable `Open Source ↗` RLS-enforced chunk viewer, partial-answer preservation, and centralized Supabase session reconciliation (`_reconcile_auth_session`).
- **Automated Test Baseline:** `15/15` UI tests passing on `59ff9bc`; full regression suite will be re-run after each Phase 12 stage.

---

## 3. Reused vs. Modified vs. Added Components

### Reused Unchanged (Source of Truth)
- `src/services/auth_service.py`, `src/models/auth.py` (Supabase Auth, roles, disabled-user blocking)
- `src/services/document_extractor.py`, `src/services/text_processor.py`, `src/services/chunking_service.py`
- `src/services/embedding_service.py` (`all-MiniLM-L6-v2` 384-d + LRU cache)
- `src/repositories/document_repository.py`, `src/repositories/retrieval_repository.py`, `src/repositories/supabase_rest.py`
- `src/services/prompt_guard.py` (prompt-injection sanitization & leakage checks)
- `src/services/llm_service.py` (local Ollama `qwen2.5:1.5b` + optional cloud adapters)
- `migrations/001`–`005` (PostgreSQL remains the authoritative system of record)

### Modified Minimally (Additive, Backward-Compatible)
- `requirements.txt` — add `neo4j>=5.25.0,<6.0.0`
- `.env.example` — document `GRAPH_RAG_ENABLED` and `NEO4J_*` placeholders (no secrets)
- `src/services/ingestion_service.py` — optional non-blocking post-PG graph indexing hook & graph cleanup on delete (PG success never corrupted by Neo4j failure!)
- `src/services/retrieval_service.py` — add `retrieval_mode` (`"vector"` default, `"graph"`, `"hybrid"`) preserving exact Vector RAG behavior
- `src/services/rag_service.py` — pass through `retrieval_mode` and include graph provenance (entities & relationship paths) in `RagResponse`
- `src/models/rag.py` / `src/models/retrieval.py` — optional default fields for graph metadata (100% backward-compatible)
- `app.py` — add Retrieval Strategy selector (`Vector RAG`, `Graph RAG`, `Hybrid GraphRAG`), display graph entities/paths under answers, and add `Graph Explorer` tab
- `README.md` — document Hybrid GraphRAG architecture, Neo4j setup, Cypher examples, and test results

### Added (New Package `src/graph/` + Docker + Docs + Tests)
- `docker-compose.neo4j.yml` — pinned `neo4j:5.26.2-community`, localhost-only ports (`127.0.0.1:7474`, `127.0.0.1:7687`), persistent named volumes, conservative memory (`512m` heap, `256m` page cache), healthcheck
- `src/graph/`: `graph_models.py`, `graph_config.py`, `neo4j_client.py`, `graph_schema.py`, `graph_repository.py`, `entity_extractor.py`, `relationship_extractor.py`, `entity_resolver.py`, `graph_ingestion_service.py`, `graph_retrieval_service.py`, `graph_deletion_service.py`, `graph_health.py`, `__init__.py`
- `scripts/`: `verify_neo4j_graphrag.py` (isolated synthetic learning/verification + multi-tenant security tests), `benchmark_graphrag.py` (100 / 1,000 / 10,000 entity benchmarks)
- `tests/test_graph_*.py` — comprehensive unit, extraction, resolution, ingestion, deletion, retrieval, hybrid fusion, and security tests
- `docs/graphrag/00`–`11` + `phase-12-final-report.md`

---

## 4. Compatibility, Security, Memory & Community Edition Limits

| Risk Area | Assessment & Mitigation |
| --- | --- |
| **Memory on 16 GB CPU laptop** | PyTorch embeddings (`~525 MB`) + Ollama `qwen2.5:1.5b` (`~1.2 GB`) + Neo4j Community (`512m` heap / `256m` page cache ≈ `~900 MB` container RSS) fits comfortably inside `16 GB` host / `7.55 GiB` Docker RAM. |
| **Cross-tenant graph leakage** | Neo4j Community Edition has **no per-user RBAC or multi-database RLS** (Enterprise-only!). **Mitigation:** Every node & relationship carries `user_id`; every Cypher query is parameterized and strictly filters `user_id = $user_id`; entity IDs are scoped by `(user_id, entity_type, normalized_name)`; every returned `document_id`/`chunk_id` is **re-validated against PostgreSQL RLS** before reaching the LLM or UI. |
| **Cypher injection** | Zero user-supplied Cypher; zero LLM-generated Cypher. Deterministic Python builders + parameterized `$params` only; allowlisted relationship types and bounded hop depths (`1..3`). |
| **Prompt injection during extraction** | Reuse `sanitize_untrusted_chunk()` before sending chunks to Ollama for extraction; validate JSON strictly with Pydantic and verify entities/evidence exist inside the source chunk text. |
| **Neo4j outage / cloud hosting** | Streamlit Community Cloud cannot run Neo4j locally; `GRAPH_RAG_ENABLED` and health checks degrade gracefully to **Vector RAG fallback** with zero auth bypass. |
| **Neo4j Community Edition limits** | Single user DB (`neo4j`), no Enterprise RBAC, no clustering, no online backup. Ideal for local self-hosted single-node portfolio/learning deployments at `₹0`. |
