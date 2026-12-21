# Phase 11 Implementation Plan — RAG Performance Optimization & Data Structure Improvements

**Project:** Mini Knowledge AI – RAG Assistant  
**Repository:** `https://github.com/mayur3795/rag-knowledge-assistant` (`main`, clean commit `8c99d6e`)  
**Primary Reference:** [rag-data-structures-performance-audit.md](rag-data-structures-performance-audit.md)  
**Cost Policy:** Strict `₹0` (existing Python, Streamlit, Supabase Auth/PostgreSQL/pgvector, `all-MiniLM-L6-v2`, Ollama `qwen2.5:1.5b`)

---

## 1. Current Implementation & Verified Bottlenecks

| Stage | Current Code Path | Verified Bottleneck (Before Phase 11) |
| --- | --- | --- |
| **11.1 Session Validation** | `app.py` tracks `auth_session_validated_at` (`60s` TTL), but `RagService.answer_question()`, `RetrievalService.retrieve()`, and `IngestionService.*` unconditionally call `AuthService.validate_session()` (`verify_remote=True`). | **4 redundant HTTPS calls** per RAG question (`/auth/v1/user` + `/rest/v1/user_profiles` in both `RagService` and `RetrievalService`). Measured `auth_validate_remote`: **`1,144.33 ms` median** (`retrieval_service_default`: `740.51 ms` vs `postgrest_match_chunks_only`: `265.77 ms`). |
| **11.2 Document Listing Pagination** | `public.list_user_documents` (`migrations/004_db_reliability.sql`) runs `LEFT JOIN document_chunks` + `GROUP BY d.id` **before** `ORDER BY created_at DESC LIMIT p_limit OFFSET p_offset`. | Scans/aggregates all user chunks prior to limiting results (`120.804 ms` in audit at `10,000` chunks). |
| **11.3 Duplicate Detection** | `DocumentRepository.find_completed_document()` calls `self.list_documents(session, limit=100)` and linearly scans in Python. | Aggregates chunk counts across up to 100 docs (`865.20 ms` median live API) and **misses duplicates beyond 100 documents**. |
| **11.4 Query Embedding Cache** | `EmbeddingService.embed_query()` invokes `embed_texts([query.strip()])` on every call with no LRU cache. | Recomputes PyTorch CPU forward pass on repeated identical queries (`9.6416 ms` median, `p95=21.05 ms`, `N=100`). |
| **11.5 Retrieval Result Cache** | No chunk retrieval cache exists. | **Not implemented (security decision):** Without a remote DB check against `current_user_is_active()` and a DB-maintained `corpus_epoch`, an in-memory cache risks serving stale or unauthorized chunks to a user disabled out-of-band by an admin. Checking `corpus_epoch` remotely defeats a `<1 ms` cache vs the `265.77 ms` PostgREST RPC. |
| **11.6 Vector Retrieval SQL** | `match_document_chunks` uses `WHERE (filter_document_id IS NULL OR dc.document_id = filter_document_id)` and selects `content`/`metadata` inside the candidate CTE before `LIMIT match_count`. | Conditional `OR` degrades planner clarity when filtering by `document_id`; fetches `content`/`metadata` for up to `30` candidate rows before discarding `27`. |
| **11.7 Index Audit** | Live `pg_indexes` shows `idx_documents_user_id (user_id)` alongside `idx_documents_user_status_created (user_id, status, created_at DESC)`. | `idx_documents_user_id` is a strict leading-column prefix (redundant write overhead); missing partial composite index `idx_documents_user_dedup` for targeted duplicate lookup. |

---

## 2. Proposed Changes & Affected Files

- **`app.py`** — Bind `auth_session_validated_at` to `(user_id, token_fingerprint)` (SHA-256 prefix, never storing raw token twice), clear on logout/error/user-switch, and forward `verify_remote=False` to `IngestionService` / `RagService` after `main()` enforces the `60s` TTL. Keep `Admin Panel` always remotely verified (`verify_remote=True`).
- **`src/services/retrieval_service.py`** — Add `verify_remote: bool = True` (safe default) to `_validate_session`, `retrieve`, and `retrieve_from_request`.
- **`src/services/rag_service.py`** — Add `verify_remote: bool = True` (safe default) to `_validate_session` and `answer_question`; pass `verify_remote=False` to `retrieval_service.retrieve` after validating once.
- **`src/services/ingestion_service.py`** — Add `verify_remote: bool = True` (safe default) to `list_user_documents`, `get_user_document`, `delete_user_document`, and `ingest_document`.
- **`src/repositories/document_repository.py`** — Replace `find_completed_document()` full-list RPC scan with targeted RLS-enforced `GET /rest/v1/documents` (`file_name`, `file_size`, `status=completed`, `order=created_at.desc,id.desc`, `limit=1`). Preserve exact duplicate semantics (and document SHA-256 hashing as a future backward-compatible migration).
- **`src/services/embedding_service.py`** — Add bounded (`maxsize=256`), thread-safe (`RLock`) `OrderedDict` LRU cache strictly in `embed_query()`. Key includes `(model_name, resolved_cache_dir, device, normalize_embeddings, expected_dimension, query.strip())`. Store immutable `tuple[float, ...]` and return `list(...)` defensive copy; never cache failures or document batch embeddings.
- **`migrations/005_phase11_query_perf.sql` + `migrations/005_phase11_query_perf_rollback.sql`** — Drop `idx_documents_user_id`, add partial `idx_documents_user_dedup`, paginate `list_user_documents` via CTE before chunk counting, split `match_document_chunks` into unfiltered vs filtered branches with late row lookup while preserving `SECURITY INVOKER`, `search_path = public, pg_temp`, `statement_timeout = '10000'`, and `hnsw.iterative_scan = strict_order`.
- **Tests:** Expand `tests/test_app_ui.py`, `tests/test_document_repository.py`, `tests/test_embedding_service.py`, `tests/test_retrieval_service.py`, `tests/test_rag_service.py`, `tests/test_database_reliability.py`, and `tests/test_security_isolation.py`.

---

## 3. Security Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| Stale auth cache serving disabled user | `verify_remote=False` is **only** passed inside `app.py` after `main()` validates the `60s` TTL and token fingerprint, and **every** PostgREST table query / RPC still enforces JWT verification + RLS + `public.current_user_is_active()` in PostgreSQL. Any `401`/`403`/`42501` clears session state immediately. |
| Token refresh leaving stale validation timestamp | `auth_session_token_fp` (16-hex SHA-256 prefix) invalidates TTL immediately whenever `access_token` changes. |
| Cross-user cache leakage | Query embedding cache is pure math (text → 384-d tuple, zero user/document data). Retrieval result cache is **intentionally omitted** because disabling/corpus changes cannot be observed reliably without a remote DB round-trip. |
| Cached embedding mutation | Immutable `tuple[float, ...]` stored internally; every return produces a fresh `list[float]`. |
| Duplicate detection exposing other users | Targeted `GET /rest/v1/documents` runs strictly under the caller's JWT and RLS (`auth.uid() = user_id`). |

---

## 4. Baseline Measurements (Before Phase 11)

- **Automated Regression Suite:** `128/128` passed (`22.469s`).
- **Live PostgreSQL (`inspect`):** `PostgreSQL 17.12`, `pgvector 0.8.2`, `0` real documents / `0` chunks.
- **Local CPU Microbenchmarks (`scripts/benchmark_phase11.py --mode micro`):**
  - Process RSS: `75.0 MB` start → `521.46 MB` after model load → `521.71 MB` end
  - Query preprocessing (`N=200`): `0.0195 ms` median (`p95=0.0218 ms`)
  - Cold embedding load + query: `17,397.45 ms`
  - Distinct warm query embedding (`N=20`): `9.9409 ms` median (`p95=12.2267 ms`)
  - Repeated identical query embedding (`N=100`): `9.6416 ms` median (`p95=21.0511 ms`, `max=34.9394 ms`)
  - Context preparation (`N=200`): `0.4044 ms` median
  - Citation validation (`N=200`): `0.0214 ms` median
- **Live API Benchmarks (`scripts/benchmark_phase11.py --mode api`):**
  - `auth_validate_remote` (`N=5`): `1,144.33 ms` median (`min=497.96 ms`, `max=1,804.81 ms`)
  - `find_completed_document` (`N=5`): `865.20 ms` median (`min=264.53 ms`, `max=902.07 ms`)
  - `postgrest_match_chunks_only` (`N=8`): `265.77 ms` median (`min=249.90 ms`, `p95=862.61 ms`)
  - `retrieval_service_default` (`N=5`): `740.51 ms` median (`min=732.79 ms`, `max=904.58 ms`)
  - `rag_complete`: `8,031.27 ms` total (`retrieval_ms=730.0`, `llm_ms=6,812.4`)
- **Live `EXPLAIN (ANALYZE, BUFFERS)` baseline & post-change comparison:** Completed across `100` / `1,000` / `10,000` synthetic chunks (`0` rows persisted); full before/after tables and RLS InitPlan analysis recorded in [phase-11-performance-report.md](phase-11-performance-report.md).
