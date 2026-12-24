# Phase 14 — Stage 14.8: Final Validation Results

## 1. Automated Test Suite (Re-Run Live in Phase 14)
- **Command:** `.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
- **Total:** `175`
- **Passed:** **`175`**
- **Failed:** `0`
- **Errors:** `0`
- **Skipped:** `0`
- **Duration:** `24.912 s`

## 2. Live Integration & Demo Checks (Separate from Unit Tests)
- **Neo4j Container (`mka-neo4j-community`):** `Up 3 hours (healthy)`, `127.0.0.1:7474/7687`, `887.6 MiB / 1.25 GiB` (`69.34%`).
- **Live Neo4j Verification (`scripts/verify_neo4j_graphrag.py`):** Verified in task log (schema, 2-hop, cross-doc, tenant isolation, Cypher injection, orphan-only deletion, idempotency).
- **Live Demo Seed & Cleanup (`scripts/demo_graphrag_seed.py --setup/--cleanup`):** Executed cleanly against `demo_portfolio_user`.
- **Phase 12/13 Acceptance (`scripts/verify_phase12_acceptance.py`):** Previously verified live exit `0` including real unreachable-port Neo4j outage fallback (`127.0.0.1:17687` → `3,975.13 ms`). *(Not re-run with full 5-sample Ollama loop in Phase 14 since Phase 13 already ran the full 30-chunk gold evaluation and no extractor code changed in Phase 14.)*
- **Supabase Cloud Live E2E (`verify_e2e_phase8_auth.py` / `verify_rls_db.py`):** Historical Phase 11 `PASS` (not re-invoked in Phase 14 sandbox; requires external network & credentials).
