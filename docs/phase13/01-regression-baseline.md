# Phase 13 — Stage 13.2: Regression Baseline

Recorded prior to any Phase 13 code modifications on branch `feature/phase-12-hybrid-graphrag`.

## 1. Automated `unittest` Suite Baseline
- **Total tests:** `165`
- **Passed:** `165`
- **Failed:** `0`
- **Errors:** `0`
- **Timeouts:** `0`
- **Duration:** `42.491 s`

## 2. Live Phase 12 Acceptance Baseline (`scripts/verify_phase12_acceptance.py`)
| Check | Status | Measured Value |
|---|---|---|
| Vector-only retrieval | `PASS` | `pgvector` path unchanged |
| Graph-only retrieval (multi-hop + cross-doc) | `PASS` | `PostgreSQL` 2-hop + `SHARES_ENTITY:Orion` |
| Hybrid retrieval fusion | `PASS` | Dual-evidence score `0.887` (boosted from `0.68`) |
| Citation validation | `PASS` | Filtered `["[S9]", "ghost.pdf"]` |
| No-context handling | `PASS` | Returned `INSUFFICIENT_CONTEXT_ANSWER` |
| Real Neo4j outage fallback (`127.0.0.1:17687`) | `PASS` | `3,975.13 ms` fallback to Vector RAG |
| Tenant isolation & Graph Explorer | `PASS` | Zero cross-user leak |
| Mandatory PG RLS re-validation | `PASS` | Revoked/deleted doc dropped |
| Disabled-user rejection | `PASS` | Blocked pre-Neo4j/LLM |
| Graph deletion & orphan cleanup | `PASS` | `1` doc, `1` chunk, `1` rel, `1` orphan entity |

## 3. Extraction Quality Baseline (Prior 5-Chunk Sample, `qwen2.5:1.5b`)
- **Entities (micro):** Precision `1.000`, Recall `0.333`, F1 `0.500` (`TP=6, FP=0, FN=12`)
- **Relationships (micro):** Precision `1.000`, Recall `0.125`, F1 `0.222` (`TP=1, FP=0, FN=7`)
- **Latency (CPU-only):** median `13,135.78 ms`, P95 `30,771.83 ms`
- **Note:** Phase 13 Stage 13.3 replaces this small 5-chunk sample with a reproducible **30-chunk, 100+ entity, 60+ relationship** gold-labeled dataset and measures baseline cleanly on that exact dataset before modifying extraction code.

## 4. Performance Baseline (`n=20`, Windows CPU-only, Docker Desktop WSL2)
| Scale | Query | Server med / P95 | Bolt Overhead med / P95 | Client Total med / P95 | `dbHits` |
|---|---|---|---|---|---|
| `100` | `find_entities` | `2.0` / `8.0 ms` | `35.96` / `59.81 ms` | `39.96` / `61.81 ms` | `302` |
| `100` | `traverse_2hop` | `2.0` / `3.0 ms` | `39.02` / `57.09 ms` | `41.02` / `59.09 ms` | `196` |
| `1,000` | `find_entities` | `2.0` / `2.0 ms` | `36.80` / `51.61 ms` | `38.70` / `53.61 ms` | `3,002` |
| `1,000` | `traverse_2hop` | `2.0` / `2.0 ms` | `39.96` / `53.37 ms` | `42.21` / `54.37 ms` | `1,096` |
| `10,000` | `find_entities` | `5.0` / `6.0 ms` | `31.02` / `42.76 ms` | `36.02` / `46.76 ms` | `30,002` |
| `10,000` | `traverse_2hop` | `2.0` / `2.0 ms` | `6.76` / `39.00 ms` | `8.76` / `41.00 ms` | `10,096` |
