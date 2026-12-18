# Performance Optimization Report (Phase 7)

This document records the concrete bottlenecks identified in Phases 1–6, the optimizations implemented in Phase 7, and actual before/after measurements on the target Windows CPU environment.

## 1. Target Environment

- **OS**: Windows
- **CPU**: `Intel(R) Core(TM) 5 210H` (8 cores / 12 logical processors, CPU-only)
- **RAM**: `15.59 GB` total (`1.32 GB` free at initial inspection)
- **Database**: Remote Supabase PostgreSQL + `pgvector` (SSL required)
- **Embedding Model**: `sentence-transformers/all-MiniLM-L6-v2` (384-d)

## 2. Bottlenecks Identified & Fixes Implemented

### A. Database Connection & `pgvector` Registration Bottleneck
- **Before**: Every `RetrievalRepository` and `DocumentRepository` call opened a fresh remote SSL TCP connection (`~2,329 ms`) AND executed `pgvector.psycopg.register_vector(conn)` (`~3,690 ms` remote catalog query `SELECT oid FROM pg_type WHERE typname = 'vector'`), causing `~6,360–6,980 ms` per query.
- **Fix**:
  - Added thread-safe `reusable_db_connection()` in `src/database.py` with `30s` idle health-check gating and automatic rollback/recovery.
  - Added `ensure_pgvector_registered()` using a `WeakSet` so `register_vector(conn)` executes once per connection rather than on every query.

### B. Embedding & Tokenizer Initialization
- **Before**: `SentenceTransformer` and `AutoTokenizer` made HuggingFace Hub HTTP metadata checks on cold start even when `.cache/models` already held the weights (`12.9 s` + warning). Also `validate_embeddings` iterated over every element in Python (`for val in raw_list: float(val)`), and an intermediate `.astype(float, copy=False)` call forced a `float32 -> float64` NumPy array copy before `.tolist()`.
- **Fix**:
  - Try `local_files_only=True` first in both `_default_model_loader` (`embedding_service.py`) and `_load_hf_tokenizer` (`chunking_service.py`), falling back to network download only when uncached.
  - Vectorized `validate_embeddings` for numeric NumPy arrays (`np.isfinite(vectors).all()` + direct `vectors.tolist()` without an intermediate `float64` copy, cutting 500-call conversion overhead from `4.49 ms` to `3.02 ms`).
  - Shared the cached `SentenceTransformer` tokenizer (`get_cached_tokenizer`) instead of loading a duplicate tokenizer instance during chunking.
- **Warm Embedding Latency Investigation (`11.9 ms` vs `44.1 ms`)**:
  - Single-sample (`N=1`) timing right after cold model load fluctuated between `11.9 ms` and `44.1 ms` due to Windows CPU scheduling/clock-boost variance and the extra `float32 -> float64` copy.
  - Over `N=10` warm calls after removing the extra `astype` copy, `warm_emb_median_ms` stabilized at **`9.9 ms`** (`min=6.9 ms`, `max=18.7 ms`, `550.0%` multi-core CPU across 12 logical processors).

### C. Memory & File Handling
- **Before**: `_extract_pdf_pages` wrote `file_bytes` to an isolated temp file and read it back into a second `buffered_pdf` bytes object. `IngestionService` also validated the uploaded file twice.
- **Fix**:
  - Eliminated the duplicate `buffered_pdf` allocation in `document_extractor.py` and added `extract_validated_document()` so validation runs once per upload.

### D. LLM & Streamlit Optimizations
- **LLM**: Short-circuits `no_context` queries before calling Ollama (`0.0 ms` LLM latency), limits retrieved context to `3600` chars (`Top-K = 3`), caps `num_predict = 300`, sets `num_ctx = 2048`, and sets `keep_alive = "5m"` with HTTP `requests.Session` keep-alive.
- **Streamlit**: `app.py` shares a single `@st.cache_resource` `EmbeddingService` across both `IngestionService` and `RagService`, and caches `list_documents()` in `st.session_state["cached_documents"]` so chat reruns do not re-query Supabase unnecessarily (verified by `test_chat_submission_displays_answer_and_citations`).

## 3. Measured Before / After Comparison

Measured via `scripts/benchmark_rag.py` and `scripts/verify_e2e_rag.py` against live Supabase PostgreSQL and local Ollama `0.40.23` (`qwen2.5:1.5b`, `986 MB`):

| Metric | Phase 6 Baseline (Before) | Phase 7 Optimized (After) | Notes |
| --- | --- | --- | --- |
| Warm Retrieval Latency | `6,361.8 ms` (`N=1`) | `982.6 ms` median (`N=3`, Ollama running) | **6.47x faster (`-84.6%`)** via `reusable_db_connection` + `ensure_pgvector_registered` |
| End-to-End No-Context RAG (`rag_no_ctx_ms`) | N/A | `1,269.6 ms` (`0.0 ms` LLM) | Live Supabase; LLM short-circuited |
| Warm Query Embedding | `11.9 ms` (`N=1`) | `9.9 ms` median (standalone, `550%` CPU) / `100.5 ms` median (`min 6.6`, `max 309.8 ms` under Ollama RAM contention, `312.2%` CPU) | Direct `vectors.tolist()` eliminates `float64` copy |
| Cold Embedding Load (`cold_emb_ms`) | `12,925.4 ms` (with HF Hub HTTP check) | `14,162.5–15,827.3 ms` (offline `local_files_only=True`, no HF warnings) | Eliminated HF Hub HTTP check; PyTorch cold import dominates |
| Process RSS After Embedding Load | `504.8 MB` | `417.4–503.4 MB` | Single shared `all-MiniLM-L6-v2` instance |
| Live Ollama Generation (`qwen2.5:1.5b`) | N/A | `4,719.1 ms` (benchmark) / `6,757.1 ms` (cold) | Real local CPU inference, `0` paid APIs |
| Live E2E Grounded RAG Latency | N/A | `5,197.8 ms` (TXT) / `6,703.8 ms` (multi-chunk) / `15,964.9 ms` (cold PDF) | Real Supabase + Ollama end-to-end |

> Note: `ret1_ms` (`7,049.1 ms`) includes the one-time initial SSL handshake + `register_vector` catalog lookup; subsequent queries on the reused connection drop to `982.6 ms` median. On 16 GB RAM with both PyTorch and `qwen2.5:1.5b` loaded, Windows trims working sets under memory pressure (causing occasional warm embedding paging spikes up to `309.8 ms`).

## 4. Trade-offs

- **Single Shared Connection vs Connection Pool**: A single lock-guarded reusable SSL connection (`reusable_db_connection`) matches single-user / portfolio Streamlit workloads with minimal complexity and memory overhead; high-concurrency multi-user deployments should replace it with `psycopg_pool.ConnectionPool`.
- **Context Budget (`3600` chars)**: Keeps CPU prompt-evaluation responsive on 16 GB RAM CPU-only machines while fitting `Top-K = 3` chunks; very large answers across many chunks would require increasing `RAG_MAX_CONTEXT_CHARS` and `OLLAMA_NUM_CTX`.

## 5. Phase 8 Multi-User RLS & Performance Notes

- **HNSW + RLS Recall (`pgvector 0.8.2`)**: `public.match_document_chunks` sets `SET LOCAL hnsw.iterative_scan = strict_order;` so HNSW scans continue past chunks owned by other tenants until the authenticated user's `Top-K` chunks are satisfied.
- **Measured RLS & Authenticated PostgREST Latency**:
  - Direct PostgreSQL execution of `match_document_chunks` under `SET LOCAL ROLE authenticated` (`hnsw.iterative_scan = strict_order`, rolled-back transaction in `scripts/verify_rls_db.py`) measured **`343.5 ms` warm median** (`347.4 ms` first call).
  - Live authenticated PostgREST HTTPS retrieval via `scripts/verify_e2e_phase8_auth.py` measured **`971.0 ms` median** (comparable to Phase 7's `982.6 ms` warm retrieval baseline, with full JWT/RLS enforcement).
  - Live authenticated two-user Ollama (`qwen2.5:1.5b`) RAG responses: **`11,658.8 ms`** total (`9,595.5 ms` LLM, first cold PDF query) and **`3,798.9 ms`** total (`1,656.9 ms` LLM, warm TXT query with chunk-injection neutralization).
- **Stateless Per-Request Auth + Shared Read-Only Models**: `@st.cache_resource` keeps a single `all-MiniLM-L6-v2` model and `OllamaService` shared across sessions, while per-user state (`auth_session`, `cached_documents`, `chat_messages`) stays strictly isolated in `st.session_state` keyed by `user_id`.
- **Single-Round-Trip Atomic Ingestion**: `ingest_document_with_chunks` inserts document metadata and all chunk vectors in one PostgREST RPC transaction.
