# Phase 13 — Stage 13.5: Graph Data Quality & Consistency Report

## 1. Consistency Guarantees Verified

1. **Every graph document maps to PostgreSQL:** `GraphRetrievalService` re-fetches referenced documents/chunks under the caller's authenticated Supabase RLS session via `chunk_fetcher`.
2. **Every chunk preserves provenance:** `chunk_id` uses `<document_id>:<chunk_index>` with `page_number` and `source_reference`.
3. **Invalid endpoints rejected:** `validate_relationships()` requires both `source` and `target` to match grounded chunk entities; self-loops are dropped.
4. **Tenant isolation on IDs:** `entity_id`, `relationship_id`, and `claim_id` include `user_id` inside SHA-256 hashes.
5. **Cross-document provenance preserved:** Phase 13 fixed `GraphRetrievalService.retrieve_evidence()` so `SHARES_ENTITY:...` bridge paths are retained when deduplicating same-chunk evidence.
6. **Safe deletion & shared entities:** `delete_document_graph()` deletes owned `:RELATES_TO` / `:Claim` / `:Chunk` / `:Document`, then removes **only orphaned `:Entity` nodes** with zero remaining refs inside the same `user_id`.
7. **Failure isolation & resumability:** PG commits before graph indexing runs; `get_indexed_chunk_ids()` skips already-indexed chunks on resume (`status="partial"` / `"completed"`).

## 2. Synthetic Consistency Test Suite (`tests/test_graph_consistency.py`)

| Scenario | Test Function | Status |
|---|---|---|
| Missing source document | `test_missing_source_document_dropped_by_pg_revalidation` | Covered |
| Missing source chunk | `test_missing_source_chunk_dropped_by_pg_revalidation` | Covered |
| Invalid entity endpoint & self-loop | `test_invalid_entity_endpoint_rejected` | Covered |
| Duplicate entity & relationship | `test_duplicate_entity_and_duplicate_relationship_collapsed` | Covered |
| Interrupted ingestion & resume | `test_interrupted_ingestion_resumes_without_duplicating_indexed_chunks` | Covered |
| Repeated ingestion stable IDs | `test_repeated_ingestion_with_same_entities_produces_stable_ids` | Covered |
| 2-letter preposition false match | `test_two_letter_prepositions_do_not_trigger_false_graph_matches` | Covered |
| Cross-document bridge retention | `test_cross_document_bridge_preserved_during_dedup` | Covered |
| Shared entity & orphan cleanup | Verified live via `scripts/verify_neo4j_graphrag.py` & `verify_phase12_acceptance.py` | Verified Live |
| Failed Neo4j connection fallback | Verified live against unreachable `127.0.0.1:17687` | Verified Live |
