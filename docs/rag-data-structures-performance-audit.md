# RAG Data Structures & Ultra-Low-Latency Performance Audit

**Project:** Mini Knowledge AI – RAG Assistant  
**Hardware & Runtime:** Windows 11, Intel Core 5 210H, 16 GB RAM, CPU-only (`Python 3.12.10`, `Streamlit 1.68.0`, `PyTorch`/`sentence-transformers 6.3.0`, `NumPy 2.5.5`, `Ollama qwen2.5:1.5b`)  
**Database:** Remote Supabase PostgreSQL + `pgvector 0.8.2` (`AF_INET6` direct TCP + HTTPS PostgREST)  
**Audit Mode:** Strictly read-only architecture, code, catalog, `EXPLAIN (ANALYZE, BUFFERS)`, and rolled-back scale benchmarks (`0` synthetic rows persisted).

---

## Executive Findings Summary

| # | Area | Current Implementation | Issue | Recommended Improvement | Priority |
| --- | --- | --- | --- | --- | --- |
| 1 | Auth / Retrieval Hot Path | `RetrievalService.retrieve()` calls `AuthService.validate_session(auth_session)` with `verify_remote=True` on every query. | Adds **2 sequential HTTPS round-trips** (`/auth/v1/user` + `/rest/v1/user_profiles`) per retrieval (`~550–1,300 ms`), exceeding the pgvector RPC time itself; PostgREST + RLS already verifies the JWT and `current_user_is_active()` in DB on the RPC call. | Pass a `60s` TTL-validated session from `app.py` (or add bounded per-process TTL awareness / optional `verify_remote=False` when recently validated), keeping DB RLS + `current_user_is_active()` authoritative. | **P1** |
| 2 | Document Listing RPC (`list_user_documents`) | `LEFT JOIN public.document_chunks` across **all** user docs + `GROUP BY d.id` before `ORDER BY d.created_at DESC LIMIT v_limit OFFSET v_offset`. | Measured `EXPLAIN ANALYZE` server time degrades linearly with total user chunks: `4.398 ms` (100 chunks) → `12.533 ms` (1,000 chunks) → **`120.804 ms`** (10,000 chunks / 200 docs). | Paginate `public.documents` **first** in a CTE using `idx_documents_user_status_created` (`LIMIT v_limit OFFSET v_offset`), then count chunks only for those `<= 50` returned document IDs. | **P1** |
| 3 | Duplicate Upload Lookup (`find_completed_document`) | Calls `self.list_documents(session, limit=100)` RPC (full chunk-join aggregate) and linearly scans in Python (`O(N)`). | Unnecessarily aggregates chunk counts for up to 100 docs (`~121 ms` at 10K chunks + `~300 ms` HTTP) just to check `(file_name, file_size)` existence, and misses duplicates beyond 100 docs. | Replace with targeted PostgREST `GET /rest/v1/documents?file_name=eq...&file_size=eq...&status=eq.completed&limit=1` backed by a narrow partial index. | **P1** |
| 4 | Query Embedding & Retrieval Caching | No query embedding LRU cache (`embed_query` runs PyTorch forward pass every call, `6.39 ms` median); no user-scoped TTL retrieval cache. | Repeated identical questions recompute Transformer embeddings and re-execute remote `~300–580 ms` PostgREST RPCs. | Add stateless `functools.lru_cache` for normalized query embeddings (read-only math, zero user data) + user/corpus-version-keyed TTL cache for repeated retrieval in session/service. | **P1** |
| 5 | Single-Document Filter (`filter_document_id`) | `WHERE (filter_document_id IS NULL OR dc.document_id = filter_document_id)` inside `match_document_chunks`. | `EXPLAIN ANALYZE` confirms `OR` prevents HNSW index usage when `filter_document_id` is set (`filtered_uses_hnsw=false`) and evaluates `current_user_is_active()` + B-tree scan (`4.349 ms` on 50-chunk doc; degrades to full doc sort on large 2,000-chunk docs). | Branch cleanly in PL/pgSQL (`IF filter_document_id IS NULL THEN ... ELSE ...`) and benchmark B-tree exact cosine vs HNSW on 2,000-chunk documents. | **P2** |
| 6 | Redundant B-Tree Index | Both `idx_documents_user_id (user_id)` and `idx_documents_user_status_created (user_id, status, created_at DESC)` exist on `public.documents`. | `idx_documents_user_id` is a strict leading-column prefix of `idx_documents_user_status_created`, adding write overhead on inserts/deletes with zero query benefit. | Drop `idx_documents_user_id` in a future maintenance migration while keeping `idx_documents_user_status_created`. | **P2** |
| 7 | Candidate Multiplier (`v_candidate_limit`) + TOAST Fetch | `v_candidate_limit := LEAST(GREATEST(match_count * 3, match_count), 30)` fetches `dc.content` and `dc.metadata` before `LIMIT match_count` (`3`). | Fetches up to 30 chunk payloads before discarding 27; also if one tenant owns `< 10%` of a massive multi-tenant table, `v_candidate_limit = 30` with `hnsw.iterative_scan` works only up to `hnsw.max_scan_tuples = 20000`. | Fetch `dc.id` / `dc.document_id` / distance in the candidate CTE and join `dc.content`/`dc.metadata` only for the final `match_count` rows (late row lookup). | **P2** |
| 8 | Chunking Loop Overhead | `chunk_document()` does `candidate_segments = [*window, next_seg]` list copies and re-calls `count_tokens(chunk_text)` at line 334. | Minor CPU allocation & duplicate WordPiece pass (`~4–6 ms` on small docs, `~307 ms` on 16-page PDFs). | Use `window.append`/`pop` in place and reuse the final `candidate_tokens` count instead of re-tokenizing `chunk_text`. | **P3** |
| 9 | Local vs Remote Latency Physics | Remote Supabase SSL/HTTPS RTT is `~250–305 ms` (raw `psycopg` RPC) / `~584 ms` (PostgREST HTTPS) + Ollama CPU generation is `~1.0–27.4 s`. | **1–2 ms end-to-end remote retrieval or full RAG generation is physically impossible** over internet RTT + CPU LLM inference, regardless of index tuning. | Use in-memory session/TTL cache for `< 1 ms` repeated query hits; keep local CPU `NumPy` search (`0.02–1.14 ms` up to 10K chunks) only as a future optional per-user warm cache if scale justifies it. | **P0 (Architectural Reality)** |

---

## A. Existing Data Structures

### 1. Document, Chunk & Vector Storage (PostgreSQL + `pgvector 0.8.2`)

- **Document Storage (`public.documents`):**
  - `id uuid PK` (`documents_pkey`), `user_id uuid FK -> auth.users(id) ON DELETE CASCADE` (`DEFAULT auth.uid()`), `file_name text`, `file_type text CHECK ('pdf','txt')`, `file_size bigint CHECK (> 0)`, `status text CHECK ('uploaded','processing','completed','failed')`, `created_at timestamptz`.
  - Composite index `idx_documents_user_status_created (user_id, status, created_at DESC)` and redundant `idx_documents_user_id (user_id)`.
- **Chunk Storage (`public.document_chunks`):**
  - `id uuid PK` (`document_chunks_pkey`), `document_id uuid FK -> public.documents(id) ON DELETE CASCADE`, `chunk_index integer CHECK (>= 0)`, `content text CHECK (nonempty)`, `page_number integer`, `metadata jsonb`, `embedding vector(384)`.
  - `UNIQUE (document_id, chunk_index)` (`document_chunks_document_id_chunk_index_key`), `idx_document_chunks_document_id`, and `idx_document_chunks_embedding USING hnsw (embedding vector_cosine_ops)`.
  - Chunking (`src/services/chunking_service.py`) uses `chunk_size=800` tokens, `chunk_overlap=120` tokens, storing `page_numbers`, `start_page`, `end_page`, `spans_multiple_pages`, `token_count`, `char_count` in `metadata`.
- **Vector Storage:**
  - `VECTOR(384)` (`float32` × 384 = `1,536` bytes + 8-byte header = `1,544` bytes per vector), L2-normalized (`normalize_embeddings=True`) in `EmbeddingService.embed_texts()`.
  - Distance operator `<=>` (cosine distance, equivalent to `1 - dot_product` on unit vectors) with HNSW defaults (`m=16`, `ef_construction=64`, `hnsw.ef_search=40`), plus `SET LOCAL hnsw.iterative_scan = strict_order;` inside `match_document_chunks`.

### 2. In-Memory Data Structures Audit (All 10 Evaluated)

| Data Structure | 1. Used? | 2. Where Used | 3. Appropriate? | 4. Time Complexity | 5. Memory Overhead | 6. Better Alternative? | 7. Improvement Justified? |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Dictionaries / Hash Maps (`dict`)** | **Yes** | `_MODEL_CACHE` (`embedding_service.py`), `source_map` (`rag_service.py`), `METRICS` (`observability.py`), `doc_options` (`app.py`), `st.session_state` | **Yes** | `O(1)` avg lookup (`0.0001–0.0002 ms` measured up to 100K keys) | ~64–120 B/entry + hash table slack | None for exact key lookup | **Yes** — add user-scoped TTL dict cache for repeated queries |
| **Sets (`set` / `frozenset`)** | **Yes** | `seen_keys` chunk dedup (`retrieval_service.py`, `retrieval_repository.py`), `allowed_filenames`, `SUPPORTED_EXTENSIONS`, `TRANSIENT_HTTP_STATUS_CODES` | **Yes** | `O(1)` avg membership | ~32–64 B/item | None | Already optimal |
| **Lists & Arrays (`list`)** | **Yes** | `pages`, `chunks`, `results`, `citations`, `chat_messages`, `prompts`, `lines` | **Mostly Yes** (minor copy in `chunking_service.py` line 292) | `O(1)` append, `O(N)` scan, `O(N log N)` sort | 8 B/pointer + over-allocation | Mutate `window` in place in `chunking_service.py` (`O(1)` vs `O(K^2)` copies) | Minor (`P3`), low impact |
| **Tuples (`tuple`)** | **Yes** | `_INJECTION_PATTERNS`, `_BLOCKED_BINARY_PREFIXES`, `(doc_id, chunk_index)` dedup keys, `_MODEL_CACHE` keys, frozen dataclasses | **Yes** | `O(1)` index / hash | Compact fixed header (no over-alloc) | None | Already optimal |
| **Heaps / Priority Queues (`heapq`)** | **No** | Not used (`list.sort` on `<= 10` items; `argpartition` not used since DB returns Top-K) | **Yes (unnecessary for K<=10)** | `O(N log K)` vs `O(N log N)` (`N<=30`) | Negligible | Only useful if doing client-side Top-K over `N > 1,000` chunks | **No** for current DB-side Top-K (`K<=10`) |
| **LRU Caches (`functools.lru_cache`)** | **Yes (limited)** | `_load_hf_tokenizer` (`maxsize=4` in `chunking_service.py`) | **Partial** (missing on `embed_query`) | `O(1)` hit | Doubly-linked list node + dict entry (~150 B) | Add `lru_cache(maxsize=256)` for normalized query embeddings | **Yes (`P1`)** — eliminates `6.39 ms` CPU forward pass on repeats |
| **Ordered Mappings (`OrderedDict` / `deque`)** | **Yes (`deque`)** | `collections.deque(maxlen=200)` in `OperationalMetrics` (`observability.py`); Python 3.7+ `dict` preserves insertion order | **Yes** | `O(1)` bounded append/evict | Fixed ring buffer (`200` floats = ~1.6 KB) | `OrderedDict` (with timestamp) if building a custom TTL/LRU retrieval cache | **Yes (`P1`)** if implementing bounded TTL retrieval cache |
| **Batch Processing Structures** | **Yes** | `EmbeddingService.embed_texts(batch_size=32)`, `DocumentRepository` `100`-chunk batch slices, `chunks_payload` list of dicts | **Yes** | `O(B)` per batch | `100` chunks × `384` floats ≈ `0.15 MB` (+ JSON string repr) | Pre-formatted compact `f"{val:.6f}"` vs `repr(float)` cuts JSON payload ~40% | **Yes (`P2`)** for large `>100`-chunk uploads |
| **NumPy Arrays (`numpy.ndarray`)** | **Yes** | `EmbeddingService.validate_embeddings()` (`np.isfinite(vectors).all()` + `.tolist()`) | **Yes** | `O(N*D)` vectorized C loop | `4 B/float` (`float32`): `14.65 MB` for 10K × 384-d | Use `argpartition` if ever doing local Top-K over >10K vectors | Already optimal for embedding validation |
| **PyTorch Tensors (`torch.Tensor`)** | **Indirect** | Inside `SentenceTransformer.encode()` (`device="cpu"`) | **Yes** | Transformer self-attention `O(L^2)` | `~454 MB` process RSS for PyTorch + `all-MiniLM-L6-v2` | ONNX Runtime / INT8 quantization (not justified unless cold load / CPU latency is critical) | **No** for now (keep simple `sentence-transformers`) |

---

## B. Missing or Unsuitable Data Structures & Query Patterns

1. **Missing Auth Validation TTL Inside `RetrievalService` / `IngestionService`:** `app.py` tracks `auth_session_validated_at` (`60s` TTL), yet `RetrievalService.retrieve()` calls `self._auth_service.validate_session(auth_session)` with `verify_remote=True`, forcing 2 remote HTTPS requests before every vector search (`~550–1,300 ms`).
2. **Unsuitable Full-Join Scan in `list_user_documents` & `find_completed_document`:** Joining all `document_chunks` across all user documents before `LIMIT 50` caused server execution to climb 27× (`4.4 ms` → `120.8 ms`) by `10,000` chunks. `find_completed_document` also pulls up to `100` aggregated rows just to match `(file_name, file_size)`.
3. **Missing Query Embedding Cache & Per-User Retrieval TTL Cache:** Identical or repeated questions re-run `all-MiniLM-L6-v2` and remote PostgREST RPCs unnecessarily.
4. **Unsuitable `OR` Predicate on `filter_document_id`:** `WHERE (filter_document_id IS NULL OR dc.document_id = filter_document_id)` disabled HNSW usage in `EXPLAIN ANALYZE` when filtering by a single document.

---

## C. Existing Indexes & Live `EXPLAIN (ANALYZE, BUFFERS)` Findings

Inspected directly from `pg_index` and `pg_class` on live Supabase:

| Table | Index Name | Definition | Live Empty Size |
| --- | --- | --- | --- |
| `public.user_profiles` | `user_profiles_pkey` | `UNIQUE btree (id)` | `8192 bytes` (table) |
| `public.user_profiles` | `idx_user_profiles_email` | `btree (email)` | `16 kB` |
| `public.documents` | `documents_pkey` | `UNIQUE btree (id)` | `8192 bytes` (table) |
| `public.documents` | `idx_documents_user_id` | `btree (user_id)` **(Redundant)** | `16 kB` |
| `public.documents` | `idx_documents_user_status_created` | `btree (user_id, status, created_at DESC)` | `16 kB` |
| `public.document_chunks` | `document_chunks_pkey` | `UNIQUE btree (id)` | `16 kB` (table) |
| `public.document_chunks` | `document_chunks_document_id_chunk_index_key` | `UNIQUE btree (document_id, chunk_index)` | `16 kB` |
| `public.document_chunks` | `idx_document_chunks_document_id` | `btree (document_id)` | `16 kB` |
| `public.document_chunks` | `idx_document_chunks_embedding` | `hnsw (embedding vector_cosine_ops)` (`m=16, ef_construction=64, ef_search=40`) | `88 kB` |

### Live Rolled-Back `EXPLAIN (ANALYZE, BUFFERS)` Results (Synthetic Multi-Tenant Data)

| Scale | Unfiltered `match_document_chunks` (`Exec Time`) | Uses HNSW? | Shared Hit Blocks | Filtered `document_id` (`Exec Time`) | Filtered Uses HNSW? | Direct `psycopg` RPC RTT (Median) | `list_user_documents(50,0)` (`Exec Time`) |
| --- | ---: | --- | ---: | ---: | --- | ---: | ---: |
| **100 chunks** (2 docs) | `0.880 ms` (forced HNSW) / `1.979 ms` (default) | **Yes** | `178` | `1.875 ms` | No (B-tree) | `304.04 ms` | `4.398 ms` |
| **1,000 chunks** (20 docs) | `1.676 ms` (forced) / `1.703 ms` (default) | **Yes** | `849` | `2.095 ms` | No (B-tree) | `302.83 ms` | `12.533 ms` |
| **10,000 chunks** (200 docs) | `5.261 ms` (default) | **Yes** | `769` | `4.349 ms` | No (B-tree) | `299.26 ms` | `120.804 ms` |

**Key `EXPLAIN` Observations:**
- On unfiltered queries across 100, 1,000, and 10,000 chunks, PostgreSQL **automatically chose `Index Scan using idx_document_chunks_embedding`** (`0.88–5.26 ms` server execution time!).
- `current_user_is_active()` (`STABLE SECURITY DEFINER`) and `SubPlan 2` (`idx_documents_user_status_created` hashed SubPlan) executed cleanly under RLS (`Rows Removed by Filter: 1–4` across 50/50 split tenants).
- `list_user_documents` scales poorly (`4.4 ms` → `120.8 ms`) because it aggregates all chunks across all user documents before `LIMIT 50`.

---

## D. Missing vs Unnecessary Indexes

- **Redundant Index to Remove (`P2`):** `idx_documents_user_id` is redundant because `idx_documents_user_status_created (user_id, status, created_at DESC)` already covers `user_id` lookups.
- **Candidate Partial Index for Duplicate Checks (`P2`):** `CREATE INDEX idx_documents_user_dedup ON public.documents (user_id, file_name, file_size) WHERE status = 'completed';` — justified if duplicate checking is moved from `list_user_documents` to a direct `documents` query.
- **Not Needed Now:** GIN index on `document_chunks.metadata` (no JSONB predicates are queried), FTS GIN index on `content` (only needed if adding hybrid BM25+vector search later), or extra sorting indexes on `document_chunks`.

---

## E & F. Current Retrieval Algorithm vs Alternatives

- **Current Algorithm:** `pgvector` **HNSW** (`vector_cosine_ops`, `m=16`, `ef_construction=64`, `hnsw.ef_search=40`) with `SET LOCAL hnsw.iterative_scan = strict_order;` (`pgvector 0.8.2`), `v_candidate_limit = LEAST(GREATEST(match_count * 3, match_count), 30)`, similarity filter `(1 - cosine_distance) >= 0.35`, deduplication by `(document_id, chunk_index)`, and descending similarity sort (`O(K log K)` for `K<=10`).
- **Suitability by Scale:**
  - **Current / Portfolio (`<= 10K` chunks):** Optimal recall + `0.88–5.26 ms` server execution.
  - **100K chunks:** HNSW remains sub-10ms in RAM (`~150 MB` vectors + `~250 MB` HNSW graph), **provided** `shared_buffers` / RAM holds the HNSW graph and `hnsw.max_scan_tuples` (`20,000`) isn't exhausted by a tiny tenant (`< 0.1%` share of a multi-tenant table!).
  - **1M+ chunks:** Requires HNSW tuning (`m=24, ef_construction=128`), `shared_buffers`/RAM sizing (~3–5 GB), or **per-tenant / hash partitioning** (`PARTITION BY HASH (user_id)` or `user_id` denormalization onto `document_chunks`) so one tenant's scan never traverses 99% other-tenant HNSW nodes.
- **Alternative Comparisons:**
  - **Exact Scan (`enable_seqscan=on` without index):** Exact 100% recall, `< 2 ms` under ~500 chunks, degrades linearly `O(N*D)` (`>50–200 ms` at 100K chunks). Not better than HNSW at scale.
  - **IVFFlat:** Smaller index memory and faster builds than HNSW, but requires re-training `lists` as data grows and breaks/degrades severely under strict multi-tenant RLS pre-filtering (no `iterative_scan` parity). **Do NOT replace HNSW with IVFFlat.**
  - **Inner Product (`<#>`) / L2 (`<->`) on L2-Normalized Vectors:** Because `all-MiniLM-L6-v2` outputs unit-normalized vectors, cosine distance (`1 - x·y`), negative inner product (`-x·y`), and squared L2 (`2 - 2*x·y`) produce **identical rankings**. Switching operator yields negligible speedup (`~1–5%` CPU saving) compared to `~300 ms` network RTT—not worth breaking existing index/migrations.
  - **Local In-Memory NumPy Exact Scan (`mat @ q_np`):** Measured **`0.022 ms`** (100 chunks), **`0.057 ms`** (1K chunks), **`1.138 ms`** (10K chunks, `14.65 MB` RAM), **`11.16 ms`** (100K chunks, `146.48 MB` RAM). Great for single-node local caches (`<= 10K` chunks), but cannot replace PostgreSQL RLS as the system of record.

---

## G. Benchmark Results & Target Performance Analysis

### Measured Stage-by-Stage Component Latency (`audit_pipeline_benchmarks.py` & `audit_pg_explain*.py`)

| Pipeline Component | Cold | Warm Min | Warm Median | Warm P95 | Warm P99 | Warm Max | Samples / Notes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1. Query preprocessing (`validate` + `prompt_guard`) | — | `0.0103 ms` | **`0.0110 ms`** | `0.0114 ms` | `0.0172 ms` | `0.0389 ms` | `N=500` |
| 2. Query embedding (`all-MiniLM-L6-v2` CPU) | `9,656.78 ms` | `4.964 ms` | **`6.389 ms`** | `8.353 ms` | `8.430 ms` | `10.653 ms` | `N=30`; RSS `73.93 → 528.48 MB` |
| 3. Direct PG connection (`get_db` vs `reusable_db`) | `2,754.73 ms` | `902.20 ms` | **`904.86 ms`** | `906.90 ms` | `906.90 ms` | `912.14 ms` | `N=3` cold / `N=10` warm (`SELECT 1`) |
| 4a. In-memory dict lookup (`100`..`100K` keys) | — | `0.0001 ms` | **`0.0002 ms`** | `0.0003 ms` | `0.0004 ms` | `1.9969 ms` | `N=500` (`O(1)` hash map) |
| 4b. Local NumPy cosine + Top-K (`100` chunks) | — | `0.0203 ms` | **`0.0216 ms`** | `0.0566 ms` | `0.1142 ms` | `4.5345 ms` | `0.15 MB` RAM (`N=30`) |
| 4c. Local NumPy cosine + Top-K (`1,000` chunks) | — | `0.0522 ms` | **`0.0567 ms`** | `0.1235 ms` | `0.2165 ms` | `0.3786 ms` | `1.46 MB` RAM (`N=30`) |
| 4d. Local NumPy cosine + Top-K (`10,000` chunks) | — | `0.7539 ms` | **`1.1377 ms`** | `1.6097 ms` | `1.6706 ms` | `2.9049 ms` | `14.65 MB` RAM (`N=30`) |
| 4e. Local NumPy cosine + Top-K (`100,000` chunks) | — | `7.5915 ms` | **`11.1588 ms`** | `13.4848 ms` | `13.7581 ms` | `14.7521 ms` | `146.48 MB` RAM (`N=30`) |
| 4f. Live PG HNSW SQL execution (`100` / `1K` / `10K`) | — | — | `0.88` / `1.70` / `5.26 ms` | — | — | — | Server `EXPLAIN ANALYZE` |
| 4g. Live PG direct RPC round-trip (`100`..`10K`) | — | `294.69 ms` | **`299.26–304.04 ms`** | — | — | `604.61 ms` | `N=5` per scale |
| 4h. Live PostgREST `match_document_chunks` only | — | `250.78 ms` | **`583.98 ms`** | `946.14 ms` | `946.14 ms` | `1,361.79 ms` | `N=10` (no `validate_session`) |
| 4i. Full `RetrievalService.retrieve()` (live) | — | `770.63 ms` | **`820.76 ms`** | `2,093.74 ms` | `2,093.74 ms` | `2,267.13 ms` | `N=10` (includes auth + embed + RPC) |
| 5–7. Metadata filter + Top-K + Ranking (in-app) | — | — | **`< 0.05 ms`** | — | — | — | In-SQL + `<= 10` Python list sort |
| 8. Context preparation (`_prepare_context`, 3 chunks) | — | `0.0495 ms` | **`0.0716 ms`** | `0.1370 ms` | `0.1701 ms` | `0.2615 ms` | `N=200` |
| 9. Citation validation (`_validate_answer_and_citations`) | — | `0.0307 ms` | **`0.0454 ms`** | `0.0878 ms` | `0.1019 ms` | `0.1782 ms` | `N=200` |
| 10. Ollama `qwen2.5:1.5b` LLM generation | `6,816.87 ms` | — | **`1,015.41 ms`** (warm short) | — | — | `42,764.91 ms` (multi-page) | `0.0 ms` on `no_context` |
| 11. Complete RAG response | `8,787.77 ms` | — | **`2,332.07 ms`** (warm) | — | — | `45,537.41 ms` | `1,345–1,938 ms` on `no_context` |

### Target Performance Analysis (A–F)

- **A. In-memory dictionary / cache lookup (`Target: 1–2 ms`):** **ACHIEVABLE (`0.0002 ms` median)** — `5,000×` faster than 1 ms.
- **B. Warm local vector search (`Target: 1–2 ms`):** **ACHIEVABLE up to ~10,000 chunks (`0.022–1.138 ms` median in NumPy)**; at `100,000` chunks, exact NumPy scan takes `11.16 ms` median (would need local HNSW/ANN for 1–2 ms at 100K+). Inside Supabase PostgreSQL, **server-side HNSW execution** is `0.88–1.70 ms` up to 1,000 chunks and `5.26 ms` at 10,000 chunks.
- **C. Remote Supabase `pgvector` retrieval (`Target: 1–2 ms`):** **NOT ACHIEVABLE** — remote network round-trip latency alone is `~299 ms` (direct `psycopg`) and `~584 ms` (PostgREST HTTPS), plus `~230–1,300 ms` when calling `validate_session()`.
- **D. Query embedding (`all-MiniLM-L6-v2` CPU):** **`6.39 ms` warm median** (`9.66 s` cold) — cannot hit 1–2 ms uncached on CPU, **except** on cache hits (`0.0002 ms`).
- **E. Ollama generation (`qwen2.5:1.5b` CPU):** **`1.02–42.76 s`** (`0.0 ms` on `no_context`) — autoregressive CPU decoding cannot run in 1–2 ms.
- **F. Complete RAG response:** **`2.33–45.54 s`** live (`1.35–1.94 s` on `no_context`) — only an exact in-memory answer/retrieval cache hit (for retrieval only, not uncached LLM generation) operates under 1–2 ms.

---

## H. Scalability Analysis (`10` → `100,000` Documents)

Assumes `~10` chunks/doc (~600 tokens/chunk, `1,544 B` vector + `~2 KB` text/metadata/tuple overhead ≈ `~3.6 KB/row` + `~2.5 KB/row` HNSW index). *Rows `<= 1,000` docs (`10K` chunks) are backed by live `EXPLAIN` measurements; `100K`–`1M` chunks are engineering estimates.*

| Scale | Est. Chunks | Basis | Raw Vector + Row Storage | Est. HNSW Index Size | Est. PG HNSW Exec Time | Key Bottlenecks & Threshold Triggers |
| --- | ---: | --- | ---: | ---: | --- | --- |
| **10 docs** | ~100 | **Measured** | `~0.4 MB` | `~0.25 MB` | `0.88–1.98 ms` | Remote HTTPS RTT (`~300–820 ms`) & CPU LLM (`1–27 s`) dominate |
| **100 docs** | ~1,000 | **Measured** | `~3.6 MB` | `~2.5 MB` | `1.68–1.70 ms` | `validate_session` HTTPS overhead; zero DB bottlenecks |
| **1,000 docs** | ~10,000 | **Measured** | `~36 MB` | `~25 MB` | `5.26 ms` | **`list_user_documents` hits `120.8 ms`** (fix SQL CTE first!); `find_completed_document` linear scan |
| **10,000 docs** | ~100,000 | **Estimated** | `~360 MB` | `~250 MB` | `~8–20 ms` (if graph in RAM) | Exceeds Supabase Free `500 MB` DB limit; `hnsw.max_scan_tuples=20000` risk for small tenants; single-process Streamlit needs `psycopg_pool`/FastAPI |
| **100,000 docs** | ~1,000,000 | **Estimated** | `~3.6 GB` | `~2.5–3.5 GB` | `~15–40 ms` (with tuning) | **Must trigger:** Paid/dedicated PostgreSQL (`>= 8 GB` RAM), `PARTITION BY HASH (user_id)` or `user_id` column on `document_chunks`, HNSW `m=24, ef_construction=128`, background ingestion queue, hybrid FTS (`tsvector` + GIN) + cross-encoder reranker |

---

## I. Memory Optimization Opportunities

1. **Avoid duplicate `chunk_document` tokenizing & `[*window, next_seg]` list copies (`P3`).**
2. **Compact `_vector_literal()` (`P2`):** `repr(float(val))` produces ~18–20 chars per float (`~7.5 KB` JSON per chunk vs `f"{val:.6f}"` ~3.5 KB, cutting PostgREST JSON body memory & network payload ~45% during `100`-chunk batched uploads).
3. **Keep single shared `@st.cache_resource` PyTorch/`all-MiniLM-L6-v2` instance (`~454 MB` RSS)** — never instantiate `EmbeddingService` per user or per request.
4. **Late row lookup in `match_document_chunks` (`P2`):** Join `content` and `metadata` only for the final `<= 10` rows instead of `30` candidate rows.

---

## J. Caching Strategy Audit (Zero Cross-User Leakage)

| Cache Type | Recommended? | Key Design | Invalidation / TTL | User Isolation & Security | Memory Footprint |
| --- | --- | --- | --- | --- | --- |
| **Query Embedding LRU Cache** | **Yes (`P1`)** | `normalized_query_str` (stripped, case-preserved) | `maxsize=256` LRU (no TTL needed; deterministic math) | **Safe globally** — maps text string → 384-d float tuple; zero user/doc data | `256 × 1.5 KB` ≈ `0.4 MB` |
| **Auth Validation TTL Reuse** | **Yes (`P1`)** | `st.session_state["auth_session_validated_at"]` (per browser session) | `60s` TTL (`SESSION_REMOTE_VERIFY_TTL_SECONDS`) | Stored strictly per-session in `st.session_state` (`_ensure_session_isolation` clears on user change); DB RLS still enforces `current_user_is_active()` on every RPC | `< 1 KB` per session |
| **Retrieval Result TTL Cache** | **Yes (`P1`)** | `(user_id, corpus_epoch, normalized_query, top_k, threshold, filter_document_id)` | Short TTL (`30–60s`) + **must** increment per-user `corpus_epoch` on upload/delete + **must** clear on logout/disable | **Strictly scoped by `user_id`** (never global unkeyed); never stores raw JWTs; only caches already-authorized `RetrievedChunk`s inside user's session or `user_id`-keyed TTL map | `50` entries × `~5 KB` ≈ `0.25 MB` |
| **Document Metadata Cache** | **Already Implemented** | `st.session_state["cached_documents"]` + `cached_documents_owner_id` | Invalidated on upload, delete, Refresh click, user switch, or logout | Strictly isolated per `st.session_state` + verified against `session.user_id` | `< 50 KB` |
| **Frequently Accessed Chunk Cache / Redis** | **No** | — | — | External Redis violates minimal zero-infra policy and adds network hop (`~1–5 ms`) + multi-tenant auth surface | Unjustified for current scale |

---

## K. Accuracy vs. Latency Trade-Offs

- **`hnsw.iterative_scan = strict_order` vs `off`:** `strict_order` guarantees exact cosine ranking across RLS-filtered rows (no lost recall when User B owns closer vectors) at `~0.5–3 ms` extra scan cost vs `off`. **Keep `strict_order`.**
- **`hnsw.ef_search = 40`:** Good default balance; raising to `80–100` improves recall slightly at 100K+ scale with ~2× HNSW traversal time.
- **`similarity_threshold = 0.35`:** Raising threshold increases precision & triggers more `0 ms` LLM short-circuits, while risking false negatives on paraphrased queries; keep configurable.
- **Chunk size (`800` tokens / `120` overlap):** Fewer chunks = smaller DB & faster retrieval; larger context per chunk increases Ollama CPU prompt-eval time (`~2.5s` short vs `~17.5s` 3,600-char context).

---

## Prioritized Improvement Roadmap

### Group 1: Implement Immediately (High Impact, Low Risk, ₹0)

1. **Fix `list_user_documents` Pre-Limit Pagination (`P1`)**
   - *What & Why:* Paginate `public.documents` first (`LIMIT v_limit OFFSET v_offset`) before joining `document_chunks` for `COUNT(*)`, cutting `10K`-chunk listing latency from `120.8 ms` to `~2–4 ms`.
   - *Affected:* New migration `migrations/005_query_perf.sql` + rollback.
   - *Memory / Complexity / Risks:* Zero extra memory; Low complexity; Low risk (preserve exact return columns & RLS `d.user_id = auth.uid()`).
   - *Test & Measure:* `tests/test_database_reliability.py`, `scripts/verify_rls_db.py`, `EXPLAIN (ANALYZE, BUFFERS)` at `10K` chunks (`< 5 ms`).
2. **Optimize `DocumentRepository.find_completed_document` (`P1`)**
   - *What & Why:* Query `GET /rest/v1/documents?file_name=eq...&file_size=eq...&status=eq.completed&limit=1` instead of calling `list_user_documents(limit=100)`.
   - *Affected:* `src/repositories/document_repository.py` (+ optional partial index in `005`).
   - *Memory / Complexity / Risks:* Reduces payload memory; Low complexity; Must URL-encode `file_name` safely via `params` dict (already handled by `requests`).
   - *Test & Measure:* `tests/test_document_repository.py`, `tests/test_ingestion_service.py`, measure duplicate-check RPC time (`~584 ms` → `~260 ms`, DB exec `120 ms` → `< 1 ms`).
3. **Eliminate Redundant Per-Query `validate_session(verify_remote=True)` (`P1`)**
   - *What & Why:* Allow `app.py` (which already validates remotely every `60s` TTL) to skip redundant `/auth/v1/user` + `/rest/v1/user_profiles` HTTPS calls inside `RetrievalService.retrieve()` when session was verified within TTL, saving `~250–1,300 ms` per query while DB RLS + `current_user_is_active()` still block disabled/expired JWTs immediately on the RPC!
   - *Affected:* `app.py`, `src/services/retrieval_service.py`, `src/services/ingestion_service.py`.
   - *Memory / Complexity / Risks:* Zero memory; Low complexity; Ensure `AccountDisabledError` / `401` / `42501` from PostgREST still clears session immediately (already handled in `app.py`).
   - *Test & Measure:* `tests/test_app_ui.py`, `tests/test_security_isolation.py`, `scripts/verify_e2e_phase8_auth.py` (retrieval median drops from `~820–1,590 ms` to `~300–580 ms`).
4. **Add Stateless Query Embedding LRU Cache (`P1`)**
   - *What & Why:* Cache normalized `embed_query()` vectors (`lru_cache(maxsize=256)`), reducing repeated query embedding from `6.39 ms` to `0.0002 ms`.
   - *Affected:* `src/services/embedding_service.py`.
   - *Memory / Complexity / Risks:* `~0.4 MB` RAM; Low complexity; Zero multi-tenant risk (pure function of query text).
   - *Test & Measure:* `tests/test_embedding_service.py`, microbenchmark hit vs miss latency.

### Group 2: Implement Only If Benchmarks Justify It (`P1–P2`)

5. **Per-Session / User-Keyed Retrieval TTL Cache (`P1`):** Cache `RetrievalResponse` keyed by `(user_id, corpus_epoch, query, top_k, threshold, doc_id)` for `30–60s` (invalidated on upload/delete/logout). Brings repeated retrieval from `~580 ms` to **`< 0.1 ms`**, justified for interactive demos/Q&A follow-ups.
6. **Split `filter_document_id` Branch & Late Row Lookup in `match_document_chunks` (`P2`):** Remove `OR` predicate and fetch `content`/`metadata` only for final `<= 10` rows.
7. **Drop Redundant `idx_documents_user_id` & Compact `_vector_literal` (`P2`):** Remove duplicate index and format embeddings with `f"{x:.6f}"` (`~45%` smaller JSON upload payloads).

### Group 3: Future Scalability Improvements (`> 10K–100K` Documents)

8. **Denormalize `user_id` onto `document_chunks` + Hash Partitioning (`PARTITION BY HASH (user_id)`):** Needed when total chunks exceed `100K–1M` or `hnsw.max_scan_tuples=20000` causes recall drop for small tenants.
9. **Hybrid Search (PostgreSQL `tsvector` GIN + HNSW Reciprocal Rank Fusion) & Reranking:** Needed when exact keyword/acronym matching matters alongside semantic similarity.
10. **Connection Pooling (`psycopg_pool`) + FastAPI Worker + Background Ingestion Queue:** Needed when moving beyond single-process Streamlit to high-concurrency multi-user production.

### Group 4: Not Recommended for Current Project

- **Redis / External Cache Cluster:** Unnecessary external infrastructure, breaks minimal `₹0` local stack, slower (`1–5 ms` TCP) than in-process dict (`0.0002 ms`).
- **Replacing HNSW with IVFFlat or Switching `<=>` to `<#>`:** IVFFlat degrades under RLS filtering; `<#>` vs `<=>` yields negligible server gain (`< 0.1 ms`) compared to `~300–580 ms` network latency.
- **Maintaining a Global In-Memory Vector Store Replacing Supabase:** Violates database-enforced RLS isolation and single-source-of-truth persistence.
