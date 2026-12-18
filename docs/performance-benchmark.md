# Complete RAG Performance Benchmark Report (Stage 9.8)

This document records end-to-end latency, throughput, CPU, and RAM measurements gathered on the target hardware using [scripts/benchmark_rag.py](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/scripts/benchmark_rag.py).

## 1. Hardware & Software Test Environment

- **OS:** Windows (`16 GB` RAM, CPU-only, no dedicated GPU)
- **CPU:** `Intel(R) Core(TM) 5 210H`
- **Python:** `3.12.10` (`.venv`)
- **Embedding Model:** `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions, CPU)
- **LLM:** Ollama (`qwen2.5:1.5b`, local CPU HTTP API `http://localhost:11434`)
- **Database:** Remote Supabase Free PostgreSQL + `pgvector` HNSW (authenticated PostgREST/RPC with RLS)

## 2. Measured Results

### A. Memory & CPU Usage (`psutil`)
| Checkpoint | Value |
| --- | --- |
| Process RSS at startup | `74.0 MB` |
| Process RSS after loading `all-MiniLM-L6-v2` | `523.3 MB` |
| Process RSS at benchmark completion | `170.7 MB` |
| Process CPU during warm query embedding | `199.9%` (multi-core CPU) |

### B. Embedding, Auth, Extraction & Ingestion
| Operation | Measured Latency | Notes |
| --- | --- | --- |
| Cold embedding model load + first query | `23,323.4 ms` | Offline `.cache/models` PyTorch + Transformer init |
| Warm single-query embedding (`N=10`) | `50.39 ms` median / `63.4 ms` p95 | Direct NumPy validation |
| Batch embedding (`16`-page PDF → `6` chunks) | `6,507.9 ms` | CPU forward pass across ~600-token chunks |
| Supabase Auth `sign_in` | `3,477.5 ms` | Remote HTTPS `/auth/v1/token` + profile fetch |
| Supabase Auth remote session check | `2,116.0 ms` | Cached up to `60s` TTL in Streamlit UI |
| `16`-page PDF extraction & cleaning | `480.9 ms` | Strictly in-memory PyMuPDF stream |
| `16`-page PDF chunking (`6` chunks) | `849.2 ms` | WordPiece token-aware chunking |
| Small PDF (`1` chunk) E2E ingestion | `2,157.5 ms` | Includes extract, chunk, embed, Supabase RPC |
| Larger PDF (`16` pages, `6` chunks) E2E ingestion | `3,017.1 ms` | Warm model + atomic RPC |
| TXT with prompt-injection E2E ingestion | `1,063.1 ms` | Single-chunk TXT |

### C. Authenticated Retrieval & End-to-End Ollama RAG
| Scenario | Retrieval (ms) | LLM (ms) | Total (ms) | Notes |
| --- | ---: | ---: | ---: | --- |
| Multi-doc retrieval (`N=10`, User A) | `1,582.7` median / `1,668.3` p95 | — | — | Includes remote JWT check + HNSW RPC; max `3,337.4 ms` |
| Small PDF (first / cold Ollama query) | `983.0` | `6,397.2` | `7,929.9` | First `qwen2.5:1.5b` load |
| Small PDF (repeated warm query) | `1,132.0` | `1,907.0` | `3,604.8` | Model warm in Ollama (`keep_alive=5m`) |
| Larger `16`-page PDF (multi-chunk) | `1,768.0` | `15,176.2` | `17,596.7` | Top-K context (~3,600 char budget) |
| TXT with embedded prompt injection | `905.0` | `3,199.2` | `4,664.1` | Injection neutralized, TXT cited |
| No relevant context (User A) | `1,701.0` | `0.0` | `2,285.3` | Short-circuited before LLM |
| Cross-user isolation check (User B) | `1,658.0` | `0.0` | `2,241.9` | User A chunks invisible under RLS |

## 3. Production Bug Uncovered & Fixed During Stage 9.8

- **Root Cause:** `src/services/chunking_service.py` previously mutated `shared_tok.model_max_length = 1_000_000` on `SentenceTransformer.tokenizer`. On multi-chunk PDFs producing chunks between `512` and `800` tokens, PyTorch `BertEmbeddings` crashed with `RuntimeError: The size of tensor a (692) must match the size of tensor b (512)`.
- **Fix:** Removed `model_max_length` mutation on cached tokenizers (suppressing only the length warning logger temporarily during chunk token measurement) and added a regression test in [test_chunking_service.py](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/tests/test_chunking_service.py).

## 4. Known Hardware & Latency Bottlenecks

- **CPU-only `qwen2.5:1.5b` generation:** Longer multi-chunk prompts (`3,600` chars) take `~15.2s` on CPU vs `~1.9–3.2s` for concise single-chunk prompts.
- **Per-call Auth + Profile HTTPS check:** `RetrievalService.retrieve()` validates tokens against `/auth/v1/user` + `/rest/v1/user_profiles` (`~900–1,300 ms`), adding to the `~300 ms` PostgreSQL HNSW query latency.
- **Cold PyTorch import:** Initial cold model load takes `~23s` once per server process; `@st.cache_resource` amortizes this across all users/reruns.
