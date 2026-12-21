# Performance Summary — Mini Knowledge AI – RAG Assistant

This document summarizes measured CPU, memory, latency, and resource behavior on the target hardware (**Windows, Intel Core 5 210H, 16 GB RAM, CPU-only**) across Stage 9.8 (`scripts/benchmark_rag.py`) and Stage 10.5 (live `demo/` corpus validation).

---

## 1. Stage 10.5 Live Demo Corpus Measurements (6 Synthetic Documents)

| Metric / Stage | Observed Value | Notes |
| --- | ---: | --- |
| Process RSS at startup (`psutil`) | `75.0 MB` | Before loading PyTorch / embedding model |
| Process RSS after `all-MiniLM-L6-v2` load | `523.2 MB` | Single cached CPU model instance |
| Process RSS at validation end | `90.6 MB` | Memory reclaimed cleanly after cleanup |
| Cold embedding load + first query | `33,845.2 ms` | One-time per-process init (amortized by `@st.cache_resource`) |
| Warm single-query embedding (median) | `14.28 ms` | `380.6%` multi-core CPU during embedding |
| PDF extraction + cleaning (`2` pages) | `3.2–74.2 ms` | Strictly in-memory PyMuPDF stream |
| Chunking (`2`-page PDF / TXT) | `2.2–6.3 ms` | WordPiece token-aware chunking |
| E2E authenticated ingestion (1-chunk demo files) | `0.768s–3.819s` | Includes extract, chunk, embed, PostgREST RLS RPC |
| Retrieval latency (live PostgREST + RLS HNSW) | `825.0–2,220.0 ms` | Includes remote JWT validation + pgvector `strict_order` |
| Cold Ollama `qwen2.5:1.5b` query (`Q1_policy_remote`) | `27,384.19 ms` LLM (`29,594.71 ms` total) | First model load in Ollama |
| Warm repeated query (`Q1_repeat_cached`) | `5,007.47 ms` LLM (`7,091.27 ms` total) | Model warm in Ollama (`keep_alive=5m`) |
| Multi-document synthesis (`Q5_multi_doc`, 3 chunks) | `23,062.86 ms` LLM (`25,044.87 ms` total) | Grounded comparison across PDF + TXT sources |
| Chunk prompt-injection query (`Q6_chunk_injection`) | `15,535.07 ms` LLM (`17,317.05 ms` total) | Injection neutralized, facts preserved |
| No-context short-circuit (`N1_no_context`) | **`0.0 ms` LLM** (`1,345.96 ms` total) | Skipped Ollama completely |
| Blocked query prompt-injection (`N4`/`N5`) | **`0.0 ms` LLM** (`512.69–528.42 ms` total) | Blocked by `inspect_user_query()` before retrieval/LLM |

---

## 2. Stage 9.8 Multi-Chunk Benchmark Summary (`scripts/benchmark_rag.py`)

| Benchmark Checkpoint | Observed Value |
| --- | --- |
| Start / Post-Embedding / End RSS | `72.8 MB` / `490.1 MB` / `94.1 MB` |
| Cold embedding load + query | `51,652.3 ms` |
| Warm query embedding (`N=10`) | `116.19 ms` median / `131.13 ms` p95 |
| Batch embedding (`16`-page PDF → `6` chunks) | `1,050.2 ms` |
| `16`-page PDF extraction / chunking / E2E ingestion | `131.5 ms` / `307.4 ms` / `4,109.9 ms` |
| Multi-document retrieval (`N=10`) | `2,337.2 ms` median / `2,673.6 ms` p95 / `3,046.8 ms` max |
| `16`-page PDF multi-chunk Ollama RAG | `17,513.56 ms` LLM (`18,941.87 ms` total) |
| Small PDF warm repeat Ollama RAG | `2,568.66 ms` LLM (`4,388.77 ms` total) |

---

## 3. Resource & Bottleneck Takeaways

- **Cold Load Amortization:** `@st.cache_resource` keeps `EmbeddingService`, `AuthService`, `IngestionService`, and `RagService` loaded once across Streamlit reruns and users.
- **Zero-LLM Short-Circuits:** Out-of-scope (`no_context`) and prompt-injection queries consume `0.0 ms` of Ollama CPU time.
- **Latency Drivers:** On CPU-only hardware, `qwen2.5:1.5b` generation (`2.5s–27.4s` depending on cold load & prompt length) and per-call remote Supabase Auth + profile HTTPS verification (`~0.8s–2.2s` retrieval total vs `~0.3s` DB HNSW RPC) dominate end-to-end response times.

See [docs/performance-benchmark.md](performance-benchmark.md), [docs/performance-optimization.md](performance-optimization.md), and [docs/phase-11-performance-report.md](phase-11-performance-report.md) (Phase 11 before/after benchmarks: `261.1 ms` TTL-reused retrieval, `0.0032 ms` cached query embedding, Migration `005` `EXPLAIN ANALYZE`) for optimization comparisons.
