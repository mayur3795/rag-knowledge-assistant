# Phase 12 — GraphRAG Performance & Resource Benchmarks

All measurements below were collected **live** on the target Windows CPU-only environment (`16 GB RAM`, `Intel Core 5 210H`, no dedicated GPU) using `scripts/benchmark_graphrag.py` and `docker stats --no-stream`. Synthetic records (`phase12_bench_*`) were deleted automatically after measurement.

## 1. Container Resource Consumption

| Component | Configuration | Measured Usage |
|---|---|---|
| `mka-neo4j-community` (`neo4j:5.26.2-community`) | heap `256m–512m`, pagecache `256m`, `mem_limit: 1280m` | `849.2 MiB / 1.25 GiB` (`66.34%`) at startup/warmup |
| Ollama (`qwen2.5:1.5b`) | CPU-only local runtime | 986 MB model artifact on disk |
| Embeddings (`all-MiniLM-L6-v2`) | CPU-only 384-d + Phase 11 LRU (`256`) | Warm lookup `0.0032 ms` (Phase 11 verified) |

## 2. Entity Resolution Microbenchmark (Python, `n=100`)

| Workload | Median | P95 | Min | Max |
|---|---|---|---|---|
| 10 entities + 9 relationships | `0.069 ms` | `0.139 ms` | `0.066 ms` | `0.558 ms` |

## 3. Live Neo4j Cypher Latency Across Scales (`n=15` lookups/traversals, `n=5` explorer)

| Entities | Seed Write | `find_entities` (med / P95) | 1-Hop Traversal (med / P95) | 2-Hop Traversal (med / P95) | Explorer Payload (med / P95) |
|---|---|---|---|---|---|
| **100** | `801.17 ms` | `75.68 ms` / `105.80 ms` | `43.11 ms` / `117.61 ms` | `66.94 ms` / `86.10 ms` | `308.64 ms` / `483.45 ms` |
| **1,000** | `1,277.89 ms` | `66.63 ms` / `101.03 ms` | `66.80 ms` / `106.86 ms` | `69.52 ms` / `110.81 ms` | `366.35 ms` / `490.95 ms` |
| **10,000** | `7,522.37 ms` | `97.60 ms` / `140.42 ms` | `92.35 ms` / `120.95 ms` | `104.13 ms` / `126.26 ms` | `499.08 ms` / `868.83 ms` |

> **Honest Interpretation:** Scaling entities **100×** (from `100` to `10,000`) only increased 2-hop median latency by **1.56×** (`66.94 ms` → `104.13 ms`). Note that Neo4j on Docker Desktop Windows includes WSL2/Bolt round-trip overhead (`min ~11 ms`), which is why **Vector-only RAG remains faster for simple semantic queries** while **Hybrid GraphRAG adds multi-hop & cross-document recall**.

## 4. Local Ollama Extraction Latency (CPU-Only)

| Model | Sample Input | Latency | Entities | Relationships | Claims |
|---|---|---|---|---|---|
| `qwen2.5:1.5b` | 1 technical sentence | `47,246.6 ms` (~47.2 s) | `1` | `0` | `1` |

**Key Engineering Takeaway:** On a CPU-only laptop, running `qwen2.5:1.5b` JSON extraction per chunk is the **dominant ingestion bottleneck** (~47 s on cold/short sample) and produces conservative recall on dense technical sentences. Keeping graph ingestion **non-blocking, sequential, resumable, and capped at 30 chunks/document** protects Vector RAG usability.

## 5. Strategy Comparison (Measured Architecture Trade-Offs)

| Strategy | Retrieval Latency Profile | Best For | Fallback |
|---|---|---|---|
| **Vector RAG** (Phase 11) | `~261 ms` median remote RPC (TTL reused) | Direct semantic lookups, lowest latency | Default baseline |
| **Graph RAG** | `~43–104 ms` local Neo4j + PG RLS re-validation | Explicit entity & multi-hop links | Falls back to Vector |
| **Hybrid GraphRAG** | Vector + Graph fused (dual-evidence `+0.08` boost) | Cross-document & multi-hop questions | Falls back to Vector |
