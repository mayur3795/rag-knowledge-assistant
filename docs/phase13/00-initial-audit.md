# Phase 13 — Stage 13.1: Complete Initial Project Audit

## 1. Environment & Git State
- **Local workspace:** `d:\Mayur Bhagat\workspace\llm\rag-knowledge-assistant`
- **Branch:** `feature/phase-12-hybrid-graphrag` (base commit `59ff9bc`; uncommitted Phase 12 changes preserved)
- **Hardware:** Windows + WSL2, `16 GB RAM`, `Intel Core 5 210H`, CPU-only (no GPU)
- **Services observed live:**
  - `mka-neo4j-community` (`neo4j:5.26.2-community`): **Up 37 min (healthy)**, `127.0.0.1:7474/7687` only, `995.6 MiB / 1.25 GiB` (`77.78%`)
  - Local Ollama: `qwen2.5:1.5b` (`986 MB`, ID `65ec06548149`)
  - Embeddings: `sentence-transformers/all-MiniLM-L6-v2` (384-d CPU + Phase 11 LRU cache `256`)

## 2. Current Architecture
- **PostgreSQL + `pgvector` (Source of Truth):** Auth (`public.user_profiles`), RLS (`auth.uid()`), documents, chunks, 384-d embeddings, HNSW cosine index (`hnsw.iterative_scan = strict_order`), migrations `001`–`005`.
- **Neo4j Community Edition (Derived Graph):** `13` modules under `src/graph/` (`graph_models`, `graph_config`, `neo4j_client`, `graph_schema`, `entity_resolver`, `relationship_extractor`, `entity_extractor`, `graph_repository`, `graph_ingestion_service`, `graph_deletion_service`, `graph_retrieval_service`, `graph_health`, lazy `__init__`).
- **Retrieval & RAG:** `RetrievalService` (`vector` default, `graph`, `hybrid` with `+0.08` dual-evidence boost & Vector RAG fallback), `RagService` (XML boundaries, `sanitize_untrusted_chunk()`, citation verification, `no_context` short-circuit).
- **UI:** Streamlit (`app.py`) with persistent auth reconciliation, multi-file upload, ChatGPT-style thread history, RLS source viewer, sidebar retrieval selector, and zero-dependency inline SVG Graph Explorer.

## 3. Identified Findings & Root Causes

### Extraction Quality Bottleneck (Stage 13.3 Target)
1. **Zero few-shot examples** in `EXTRACTION_SYSTEM_PROMPT` (`src/graph/entity_extractor.py`): `qwen2.5:1.5b` behaves overly conservatively, emitting ~1 entity per chunk (`0.333` recall, `0.125` relationship recall).
2. **`max_tokens` ceiling (`300`):** `OllamaConfig` defaults to `300` tokens, which risks truncating multi-entity/relationship JSON arrays.
3. **Combined 3-task prompt (`entities` + `relationships` + `claims`):** Small 1.5B CPU models miss relationships when asked to also invent claim sentences in the same tight budget.
4. **No trailing-comma JSON repair:** Minor syntax quirks cause valid JSON responses to be discarded.
5. **No relationship-to-entity casing tolerance beyond `normalize_entity_name()`** (already normalized safely).

### Performance Bottlenecks (Stage 13.4 Target)
1. `find_entities` uses `CONTAINS` substring matching → `PROFILE` confirmed **`NodeByLabelScan`** (`302` → `3,002` → `30,002` `dbHits`).
2. `traverse_2hop` scales `dbHits` (`196` → `1,096` → `10,096`) because `MATCH` constrains `neighbor` alongside `WHERE start.entity_id IN $entity_ids` instead of seeking `start` directly via unique index first (`WITH` anchor).
3. Docker Desktop WSL2/Bolt round-trip overhead (`~31–46 ms`) dominates Neo4j server execution (`1–5 ms`).

### Security Findings (Stage 13.6 Target)
- **HIGH (Manual Action Required):** `.git/config` `remote.origin.url` **still contains an embedded plaintext GitHub PAT** (confirmed boolean `True`, value never printed). Zero secrets in Git history (`git log --all -p`), zero secrets in repo files. No remote Git operations allowed until user revokes/rotates PAT manually.
- **₹0 Compliance:** `0` paid APIs, `0` automatic paid fallbacks, `Ollama` default strictly local.

### Technical Debt
- Only a 5-chunk sample existed for extraction quality; Stage 13.3 introduces a reproducible **30-chunk, 100+ entity, 60+ relationship** gold-labeled dataset.
- Unclosed `BoltDriver` `ResourceWarning` emitted during `test_app_ui.py` teardown (worth noting; low risk).
- No dedicated reproducible portfolio demo seed/cleanup script yet (Stage 13.7).

## 4. Recommended Implementation Sequence
1. Stage 13.2: Record verified regression baseline (`165/165`).
2. Stage 13.3: Create 30-chunk gold dataset → measure baseline → improve prompt/few-shot/token budget/safe JSON repair → re-measure with zero grounding loss.
3. Stage 13.4: Optimize `traverse_2hop` start-node anchor & benchmark `find_entities` (exact/prefix vs `CONTAINS` vs full-text index) at `100` / `1K` / `10K`.
4. Stage 13.5: Run comprehensive graph consistency tests against synthetic failure modes.
5. Stage 13.6: Run full security & multi-tenant regression audit (including `.git/config` check without remote ops).
6. Stage 13.7: Build deterministic synthetic demo dataset + setup/cleanup script + guide.
7. Stage 13.8: Complete `docs/phase13/07-architecture-explanation.md` & `08-interview-preparation.md` (30+ Q&As).
8. Stage 13.9: Run full final regression suite & write `docs/phase13/09-final-acceptance-report.md`.
