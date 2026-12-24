# Phase 13 — Stage 13.4: GraphRAG Performance Optimization & `PROFILE` Analysis

All benchmarks were executed live on **Windows + WSL2 (`16 GB RAM`, `Intel Core 5 210H`, CPU-only)** against `mka-neo4j-community` (`neo4j:5.26.2-community`, `995.6 MiB / 1.25 GiB`). Synthetic `phase12_acc_bench` records were deleted immediately after every scale.

## 1. Evidence-Backed Cypher Optimization (`traverse_2hop` Start-Node Anchoring)

In `src/graph/graph_repository.py`, `_HOP_TRAVERSAL_CYPHER` (`1`, `2`, `3` hops) was updated to anchor `start` via `entity_id` first (`MATCH (start:Entity) WHERE start.entity_id IN $entity_ids AND start.user_id = $user_id`) before expanding `RELATES_TO*1..k`, preserving identical `ALL(n IN nodes(p) WHERE n.user_id = $user_id)` and `ALL(rel IN relationships(p) WHERE rel.user_id = $user_id)` tenant guards.

### `PROFILE` Before vs. After (`dbHits` — Lower Is Better)

| Entity Scale | Before (`dbHits`) | After Anchored (`dbHits`) | Delta | Primary Seek Operators |
|---|---|---|---|---|
| **100** | `192` | **`162`** | **`-15.6%`** | `NodeUniqueIndexSeek` + `NodeIndexSeek` |
| **1,000** | `1,092` | **`1,062`** | **`-2.7%`** | `NodeUniqueIndexSeek` + `NodeIndexSeek` |
| **10,000** | `93` | **`63`** | **`-32.3%`** | `NodeUniqueIndexSeek` + `NodeIndexSeek` |

## 2. Separated Latency Breakdown (`n=20` per query per scale, Phase 12/13 Verified)

| Entities | Query | Neo4j Server (med / P95) | Bolt/WSL2 Overhead (med / P95) | Client Total (med / P95) | `dbHits` (before opt) |
|---|---|---|---|---|---|
| **100** | `find_entities` | `2.0` / `8.0 ms` | `35.96` / `59.81 ms` | `39.96` / `61.81 ms` | `302` (`NodeByLabelScan`) |
| **100** | `traverse_1hop` | `1.5` / `2.0 ms` | `41.70` / `61.12 ms` | `42.20` / `61.12 ms` | — |
| **100** | `traverse_2hop` | `2.0` / `3.0 ms` | `39.02` / `57.09 ms` | `41.02` / `59.09 ms` | `192` → `162` |
| **1,000** | `find_entities` | `2.0` / `2.0 ms` | `36.80` / `51.61 ms` | `38.70` / `53.61 ms` | `3,002` (`NodeByLabelScan`) |
| **1,000** | `traverse_1hop` | `2.0` / `2.0 ms` | `45.81` / `56.08 ms` | `46.81` / `57.08 ms` | — |
| **1,000** | `traverse_2hop` | `2.0` / `2.0 ms` | `39.96` / `53.37 ms` | `42.21` / `54.37 ms` | `1,092` → `1,062` |
| **10,000** | `find_entities` | `5.0` / `6.0 ms` | `31.02` / `42.76 ms` | `36.02` / `46.76 ms` | `30,002` (`NodeByLabelScan`) |
| **10,000** | `traverse_1hop` | `1.0` / `3.0 ms` | `34.13` / `44.61 ms` | `34.64` / `46.61 ms` | — |
| **10,000** | `traverse_2hop` | `2.0` / `2.0 ms` | `6.76` / `39.00 ms` | `8.76` / `41.00 ms` | `93` → `63` |

## 3. Why No Speculative Full-Text Index Was Added Yet
- `find_entities` exhibits linear `dbHits` (`302` → `3,002` → `30,002`) due to `CONTAINS` triggering `NodeByLabelScan`, **but server execution remained only `2–5 ms` at `10,000` entities**.
- Docker Desktop Windows WSL2/Bolt round-trip overhead (`7–46 ms`) is **`6–20×` larger** than Neo4j server query execution.
- Adding a Neo4j full-text index post-filtered by `user_id` increases write/memory overhead (already at `77.8%` of `1.25 GiB` container limit) and is therefore correctly deferred until single-tenant entity counts exceed `~50,000`.

## 4. Retrieval Strategy Comparison (Honest End-to-End View)
| Strategy | Typical Measured Latency | Notes |
|---|---|---|
| Embedding LRU cache hit | `0.0032 ms` (warm) | Phase 11 verified |
| Entity resolution (10 ent / 9 rel) | `0.069 ms` med / `0.139 ms` P95 | Python in-memory |
| Vector-only RPC (TTL reused) | `~261 ms` med | Phase 11 verified remote PostgREST |
| Graph-only Neo4j query | `1–5 ms` server + `7–46 ms` Bolt | Plus PG RLS re-validation |
| Hybrid GraphRAG | Vector + Graph combined | Adds multi-hop/cross-doc recall; auto-fallback on outage |
