# Phase 11 Performance Report — RAG Performance Optimization & Data Structure Improvements

**Project:** Mini Knowledge AI – RAG Assistant  
**Hardware & Runtime:** Windows 11, Intel Core 5 210H, 16 GB RAM, CPU-only (`Python 3.12.10`, `Streamlit 1.68.0`, `PyTorch`/`sentence-transformers`, `Ollama qwen2.5:1.5b`)  
**Database:** Remote Supabase `PostgreSQL 17.12` + `pgvector 0.8.2`  
**Reference Audit:** [rag-data-structures-performance-audit.md](rag-data-structures-performance-audit.md) | **Plan:** [phase-11-implementation-plan.md](phase-11-implementation-plan.md)  
**Cost Policy:** Strict `₹0` (zero paid APIs, zero external infrastructure/Redis added)

---

## 1. Executive Summary

Phase 11 eliminated the highest-impact redundant network calls, CPU recomputations, and SQL inefficiencies identified in the performance audit while **preserving 100% of PostgreSQL RLS, `SECURITY INVOKER`, `current_user_is_active()`, `hnsw.iterative_scan = strict_order`, citation verification, and prompt-injection defenses**:

1. **Session Validation TTL Reuse (Stage 11.1):** Eliminated up to **4 redundant remote HTTPS calls** (`/auth/v1/user` + `/rest/v1/user_profiles` in both `RagService` and `RetrievalService`) per repeated query within the existing 60-second TTL window. Live `RetrievalService.retrieve()` median dropped **`782.12 ms` → `261.07 ms` (`3.0×` faster, `-66.6%`)**.
2. **Query Embedding LRU Cache (Stage 11.4):** Added a bounded (`maxsize=256`), thread-safe (`RLock`) `OrderedDict` LRU cache strictly for `embed_query()` with immutable tuple storage and memoized `cache_dir.resolve()`. Repeated query embedding median dropped **`9.6416 ms` → `0.0032 ms` (`3,013×` faster)**.
3. **Document Listing Pagination (Stage 11.2):** Rewrote `list_user_documents` in `migrations/005_phase11_query_perf.sql` to paginate `public.documents` FIRST (`paged_docs` takes only **`2.352 ms`** at `10,000` chunks) before counting chunks for the selected `<= 50` rows. Server inner execution at `10,000` chunks improved **`105.318 ms` → `58.240 ms` (`-44.7%`)**; the remaining `~55.9 ms` is proven by `EXPLAIN ANALYZE` to be per-row `document_chunks` RLS policy evaluation (`current_user_is_active()` + `SubPlan 3`).
4. **Targeted Duplicate Detection & Index Cleanup (Stages 11.3 & 11.7):** Replaced `find_completed_document()`'s `list_documents(limit=100)` RPC scan with a targeted RLS-enforced `GET /rest/v1/documents` backed by the new partial composite index `idx_documents_user_dedup`, removing the 100-document blind spot and dropping redundant `idx_documents_user_id`. Server query execution is **`0.25–0.39 ms`**.
5. **Vector Retrieval SQL Split & Late Row Lookup (Stage 11.6):** Removed the `OR` predicate from `match_document_chunks` (`IF filter_document_id IS NULL THEN ... ELSE ... END IF;`) and deferred `content`/`metadata` fetches until after candidate selection. HNSW (`idx_document_chunks_embedding`) remains active on unfiltered 1K/10K queries with `hnsw.iterative_scan = strict_order`.
6. **Retrieval Result Cache (Stage 11.5 — Intentionally NOT Implemented):** Deferred on security grounds because out-of-band account disabling and multi-process corpus changes cannot be observed reliably without a remote DB check.

---

## 2. Initial Performance Bottlenecks

- **Redundant Auth HTTPS Round-Trips:** `RagService.answer_question()` and `RetrievalService.retrieve()` each called `validate_session(verify_remote=True)` independently even after `app.py` validated within the 60s TTL (`auth_validate_remote`: `1,144.33 ms` baseline median; `~475–489 ms` extra per call).
- **Pre-Limit Chunk Aggregation:** `list_user_documents` joined and grouped all user chunks before `LIMIT 50 OFFSET 0` (`109.742 ms` RPC / `105.318 ms` inner at `10,000` chunks).
- **Full-List Duplicate Scan:** `find_completed_document()` invoked `list_user_documents(limit=100)`, aggregating chunks and missing duplicates past doc #100.
- **Uncached Query Embeddings:** Repeated identical queries re-ran `all-MiniLM-L6-v2` on CPU (`9.6416 ms` median, `p95=21.0511 ms`).
- **Conditional `OR` & Early Payload Fetch in `match_document_chunks`:** `filter_document_id IS NULL OR dc.document_id = filter_document_id` and early selection of `content`/`metadata` on `v_candidate_limit` (up to `30`) rows.
- **Redundant B-Tree Index:** `idx_documents_user_id (user_id)` duplicated the leading column of `idx_documents_user_status_created (user_id, status, created_at DESC)`.

---

## 3. Implemented Improvements & Modified Files

| Stage | Improvement | Files Modified / Created |
| --- | --- | --- |
| `11.1` | Session TTL reuse + SHA-256 token-fingerprint binding (`verify_remote=True` default preserved for direct callers; `Admin Panel` always remote-verified) | [app.py](../app.py), [retrieval_service.py](../src/services/retrieval_service.py), [rag_service.py](../src/services/rag_service.py), [ingestion_service.py](../src/services/ingestion_service.py) |
| `11.2` | Pre-limit document pagination CTE + deterministic `(created_at DESC, id DESC)` tie-breaker | [005_phase11_query_perf.sql](../migrations/005_phase11_query_perf.sql), [005_phase11_query_perf_rollback.sql](../migrations/005_phase11_query_perf_rollback.sql) |
| `11.3` | Targeted RLS-enforced duplicate lookup (`GET /rest/v1/documents`, `limit=1`) backed by partial index | [document_repository.py](../src/repositories/document_repository.py), [005_phase11_query_perf.sql](../migrations/005_phase11_query_perf.sql) |
| `11.4` | Bounded thread-safe `OrderedDict` LRU query embedding cache (`maxsize=256`, immutable tuples, memoized `cache_dir.resolve()`) | [embedding_service.py](../src/services/embedding_service.py) |
| `11.6` | Split unfiltered vs `filter_document_id` branches + late row lookup for `content`/`metadata` | [005_phase11_query_perf.sql](../migrations/005_phase11_query_perf.sql) |
| `11.7` | Drop redundant `idx_documents_user_id`; add partial `idx_documents_user_dedup` | [005_phase11_query_perf.sql](../migrations/005_phase11_query_perf.sql) |
| `11.8` | Repeatable benchmark & `EXPLAIN (ANALYZE, BUFFERS)` harness | [benchmark_phase11.py](../scripts/benchmark_phase11.py) |
| `11.9` | `8` new regression/security/cache/concurrency tests (`128` → `136`) | `tests/test_app_ui.py`, `tests/test_document_repository.py`, `tests/test_embedding_service.py`, `tests/test_retrieval_service.py`, `tests/test_rag_service.py`, `tests/test_security_isolation.py` |

---

## 4. Database Migrations & Index Changes

- **Applied Forward Migration:** `migrations/005_phase11_query_perf.sql` (verified `MIGRATION_005_APPLIED_OK` on live Supabase PostgreSQL 17.12).
- **Rollback Script:** `migrations/005_phase11_query_perf_rollback.sql` (restores `idx_documents_user_id`, drops `idx_documents_user_dedup`, restores Stage 9.4 `list_user_documents` and `match_document_chunks`).
- **Live Index Inventory After Migration 005 (`0` real rows present):**
  - `public.documents`: `documents_pkey`, `idx_documents_user_status_created (user_id, status, created_at DESC)`, **`idx_documents_user_dedup (user_id, file_name, file_size, created_at DESC) WHERE status = 'completed'`** (`16 kB`, newly added). **`idx_documents_user_id` removed.**
  - `public.document_chunks`: `document_chunks_pkey`, `document_chunks_document_id_chunk_index_key`, `idx_document_chunks_document_id`, `idx_document_chunks_embedding` (`hnsw vector_cosine_ops`, unchanged).
  - `public.user_profiles`: `user_profiles_pkey`, `idx_user_profiles_email`.
- **Write Overhead Trade-Off:** Net index count on `public.documents` is unchanged (`3` before → `3` after), while `idx_documents_user_dedup` is partial (`WHERE status = 'completed'`) so `'processing'`/`'failed'` writes skip it completely.
- **Duplicate Identity Note:** `(file_name, file_size)` preserves the existing project contract and is **not** content identity. Adding a nullable `content_sha256` column + backfill + partial unique index is recommended as a separate future enhancement.

---

## 5. Cache Architecture & Stage 11.5 Security Decision

### Implemented: Query Embedding LRU Cache (`EmbeddingService`)
- **Key:** `(model_name, resolved_cache_dir, device, normalize_embeddings, expected_dimension, query.strip())`
- **Structure & Thread Safety:** `collections.OrderedDict` guarded by `threading.RLock`, capped at `query_cache_size=256` (`EMBEDDING_QUERY_CACHE_SIZE`, `0` disables).
- **Safety & Isolation:** Pure math function (`query string -> 384-d float tuple`), zero user/document data stored. Document batch calls (`embed_texts`) never read or evict this cache. Exceptions are never cached. Returns fresh `list(cached)` copy on every hit so callers cannot mutate cached state.
- **Memory Footprint:** `~0.4 MB` max for `256` × 384-d vectors (`RSS` unchanged: `525.02 MB` after model load → `525.70 MB` end of microbenchmark).
- **Invalidation:** Automatic on model name, cache dir, device, normalization, or dimension change; explicit `clear_query_cache()` helper available.

### Reused: Session Validation TTL (`app.py`)
- **Key:** Existing `st.session_state["auth_session_validated_at"]` + new `auth_session_token_fp` (16-hex SHA-256 prefix of `access_token`) + `session_owner_user_id`.
- **TTL & Invalidation:** `60.0s` (`SESSION_REMOTE_VERIFY_TTL_SECONDS`). Immediately invalidated on logout, token refresh/replacement, user switch, expiry, or any `401`/`403`/`42501`/`AccountDisabledError` from PostgREST.
- **DB Authority:** Every protected PostgREST call and RPC still verifies the JWT signature and evaluates `public.current_user_is_active()` + RLS inside PostgreSQL. `Admin Panel` always runs `require_admin(verify_remote=True)`.

### Not Implemented: Retrieval Result Cache (Stage 11.5)
- **Why omitted:** If an admin disables User A out-of-band, a local in-memory chunk cache without a remote active-user check would serve private chunks to a disabled user until TTL expiry. Likewise, cross-process uploads/deletes require a DB-maintained `corpus_epoch`; fetching `corpus_epoch` remotely costs `~250 ms` HTTPS RTT, which offers negligible savings over the `261 ms` `match_document_chunks` RPC itself.
- **Safest future alternative:** Add `corpus_epoch bigint` on `public.user_profiles` maintained by triggers on `documents`, and validate `(is_active, corpus_epoch)` via a lightweight RPC before serving from a user-keyed cache—only warranted if multi-worker load or corpus size makes vector search significantly slower than HTTPS RTT.

---

## 6. Before vs. After Performance Benchmarks

> **Measurement Discipline:** PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` server times and remote HTTPS/PostgREST API times are reported **separately**. Local CPU embedding cache hits are **not** end-to-end remote retrieval or RAG generation times.

### A. Local CPU Microbenchmarks (`scripts/benchmark_phase11.py --mode micro`)

| Component | Before (Median / P95) | After (Median / P95) | Change | Notes |
| --- | ---: | ---: | ---: | --- |
| Query preprocessing (`N=200`) | `0.0195 ms` / `0.0218 ms` | `0.0094 ms` / `0.0098 ms` | — | Variance / warm CPU |
| Cold embedding load + query | `17,397.45 ms` | `6,950.43 ms` | — | OS file-cache variance |
| Distinct warm query embed (`N=20`) | `9.9409 ms` / `12.2267 ms` | `9.6618 ms` / `10.8760 ms` | Unchanged | Expected cache miss |
| **Repeated query embed (`N=100`)** | **`9.6416 ms` / `21.0511 ms`** | **`0.0032 ms` / `0.0041 ms`** | **`3,013×` faster** | `0.1948 ms` before memoizing `Path.resolve()` |
| Context preparation (`N=200`) | `0.4044 ms` / `0.5109 ms` | `0.4775 ms` / `0.5938 ms` | Unchanged | `3` chunks |
| Citation validation (`N=200`) | `0.0214 ms` / `0.0232 ms` | `0.0144 ms` / `0.0190 ms` | Unchanged | Regex validation |
| Process RSS (start → model → end) | `75.0 → 521.46 → 521.71 MB` | `74.88 → 525.02 → 525.70 MB` | `+4 MB` | Bounded (`maxsize=256`) |

### B. Live Remote API Benchmarks (`scripts/benchmark_phase11.py --mode api`)

| Operation (Remote HTTPS + Auth + RLS) | Before (Median / P95 / Max) | After (Median / P95 / Max) | Change |
| --- | ---: | ---: | ---: |
| `auth_validate_remote` (`N=5`) | `1,144.33` / `1,189.75` / `1,804.81 ms` | `536.43` / `1,144.74` / `1,301.14 ms` | Remote RTT variance (skipped within 60s TTL) |
| `find_completed_document` (`N=5`) | `865.20` / `886.17` / `902.07 ms` | `885.39` / `915.70` / `916.07 ms` | Remote RTT dominates on 0-1 real docs; eliminates `10K`-chunk DB scan & 100-doc cap |
| `postgrest_match_chunks_only` (`N=8`) | `265.77` / `862.61` / `902.36 ms` | `279.75` / `369.15` / `524.05 ms` | Baseline HTTPS RTT (`~260–280 ms` floor) |
| **`RetrievalService.retrieve()` (TTL reused)** | **`740.51` / `746.15` / `904.58 ms`** | **`261.07` / `264.38` / `287.68 ms`** | **`-64.7%` (`2.84×` faster vs baseline; `3.0×` vs same-run `782.12 ms`)** |
| **Complete RAG (`rag_complete`)** | `8,031.27 ms` (`ret=730.0`, `llm=6,812.4`, **`auth_overhead=488.9 ms`**) | `5,680.72 ms` (`ret=270.0`, `llm=5,410.63`, **`auth_overhead=0.09 ms`**) | **`~949 ms` redundant auth/retrieval eliminated** |

### C. Live Rolled-Back PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` (Server Execution Only)

Synthetic multi-tenant 50/50 split (`authenticated` JWT role, strict RLS active, `0` rows persisted).

| Scale | Metric | Before Migration 005 | After Migration 005 | Uses Target Index? |
| --- | --- | ---: | ---: | --- |
| **100 chunks** (`2` docs) | `list_user_documents` RPC / inner | `8.569` / `2.083 ms` | `5.328` / `1.888 ms` | Seq/small table |
| **100 chunks** | `dedup_lookup` | `0.256 ms` | `0.254 ms` | Small table |
| **100 chunks** | `match_document_chunks` unfilt. / filt. (RPC) | `5.129` / `2.539 ms` | `5.305` / `3.700 ms` | Small table |
| **1,000 chunks** (`20` docs) | `list_user_documents` RPC / inner | `35.915` / `11.286 ms` | `19.812` / `13.732 ms` | Composite / `idx_documents_user_status_created` |
| **1,000 chunks** | `dedup_lookup` | `0.332 ms` | `0.311 ms` | **`idx_documents_user_dedup` = Yes** |
| **1,000 chunks** | `match_document_chunks` unfilt. late / filt. split | `2.536` / `4.835 ms` | `2.618` / `2.586 ms` | **HNSW = Yes** (unfiltered) |
| **10,000 chunks** (`200` docs) | **`list_user_documents` RPC / inner** | **`109.742` / `105.318 ms`** | **`64.896` / `58.240 ms`** (`paged_docs=2.352 ms`!) | **`idx_documents_user_status_created` = Yes** |
| **10,000 chunks** | `dedup_lookup` | `0.291 ms` | `0.353 ms` | **`idx_documents_user_dedup` = Yes** |
| **10,000 chunks** | `match_document_chunks` unfilt. late / filt. split | `4.936` / `4.333 ms` | `5.488` / `4.336 ms` | **HNSW = Yes** (unfiltered) |

**Why `list_user_documents` at `10,000` chunks stopped at `58.24 ms` instead of `2–4 ms`:**  
`EXPLAIN (ANALYZE, BUFFERS)` proved `CTE paged_docs` completes in **`2.352 ms`**. The remaining **`55.9 ms` (`96%`)** is per-row RLS filter evaluation on `public.document_chunks` (`current_user_is_active()` + `SubPlan 3` across the `2,500` newly inserted, unvacuumed chunks of the `50` paged documents — `Heap Fetches: 2500`). Down ~45% from `105.3 ms` because we no longer scan the other `2,500` user chunks! We intentionally kept `SECURITY INVOKER` and did **not** bypass `document_chunks` RLS.

---

## 7. Security & Regression Verification

- **Automated Unit & UI Regression Suite:** `136/136` tests passed (`128` Phase 10 baseline + `8` new Phase 11 tests covering TTL reuse, token-fingerprint invalidation, disabled-user RPC logout, targeted dedup edge cases, LRU hit/miss/eviction/immutability/concurrency/model-key invalidation, `verify_remote` forwarding, single validation in `RagService`, and cross-user dedup isolation).
- **Live PostgreSQL RLS (`scripts/verify_rls_db.py`):** **9/9 PASS** (`role='user'` enforcement, self-promotion blocked `42501`, admin RPC blocked for normal user, cross-user read/search/insert/delete blocked, anon blocked `42501`, disabled user blocked from retrieval RPC `42501`, `0` synthetic rows persisted).
- **Live Auth & Multi-User E2E (`scripts/verify_e2e_phase8_auth.py`):** **PASS** (invalid creds/refresh/JWT rejected, anon rejected, live User A/B isolation, live PDF/TXT upload, prompt injection neutralized, cross-user RAG returned `no_context`, disabled user rejected, clean cleanup).
- **Policy Compliance:** Zero real user docs touched (`documents_total=0`, `document_chunks_total=0`), zero paid services, zero secrets exposed.

---

## 8. Known Limitations & Future Scaling Recommendations

1. **Remote HTTPS RTT Floor (`~250–280 ms`):** Uncached remote Supabase retrieval cannot reach `1–2 ms` over the internet regardless of PostgreSQL index tuning.
2. **CPU LLM Generation (`1–27 s`):** Ollama `qwen2.5:1.5b` CPU decoding dominates complete RAG latency on non-`no_context` answers.
3. **`document_chunks` Per-Row RLS InitPlan Overhead:** At `10K+` chunks, wrapping `public.current_user_is_active()` in `(SELECT public.current_user_is_active())` inside the RLS policy (PostgreSQL InitPlan) can avoid per-row function calls while preserving identical security semantics.
4. **Content-Based Deduplication:** Optional `content_sha256` column + backfill + partial unique index for true content identity (currently `(file_name, file_size)`).
5. **Larger Multi-Tenant Scale (`>100K` chunks):** Denormalize `user_id` onto `document_chunks`, consider `PARTITION BY HASH (user_id)`, add hybrid `tsvector` + GIN search, and evaluate `psycopg_pool` / FastAPI worker architecture.
