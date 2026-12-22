# Phase 12 — Final Hardening & Acceptance Report: Advanced Hybrid GraphRAG

## A. Final Classification

**B. GRAPHRAG READY WITH DOCUMENTED LIMITATIONS**

Hardening and acceptance verification completed on branch **`feature/phase-12-hybrid-graphrag`** (**0 commits, 0 pushes, 0 merges, 0 rebases, 0 history rewrites**).

Two real bugs uncovered during live acceptance testing were fixed minimally and re-verified across the full `165`-test suite:
1. **Cross-document bridge preservation (`src/graph/graph_retrieval_service.py`):** Same-chunk deduplication previously dropped `SHARES_ENTITY:...` bridge labels when a higher-scoring traversal edge pointed to the same chunk; now preserved via ` | <bridge_path>`.
2. **2-letter preposition false-positive match (`src/graph/graph_retrieval_service.py`):** `extract_query_terms()` allowed 2-letter tokens (`"on"`, `"in"`, etc.), causing `"Quantum bananas on Mars?"` to falsely match `"orion"` via `CONTAINS` substring search; minimum token length raised to `3`.

Also improved `src/graph/graph_repository.py` `find_entity_mentions()` null filtering (`head([t IN collect(cl.text) WHERE t IS NOT NULL])`).

---

## B. Automated & Live Verification Results

### 1. Complete `unittest` Suite
- **Result:** **`165/165` PASSED** (`0` failures, `0` errors, `0` timeouts, `42.491 s`) after both hardening fixes.
- Prior fixture/signature errors and UI cold-start timeout did not recur.

### 2. GraphRAG Integration Regression (`scripts/verify_phase12_acceptance.py`, exit `0`)

| Check | Result | Notes |
|---|---|---|
| Vector-only retrieval | `PASS` | `pgvector` path unchanged, zero graph paths |
| Graph-only retrieval (multi-hop + cross-doc) | `PASS` | Reached `PostgreSQL` (2-hop) + `SHARES_ENTITY:Orion` |
| Hybrid retrieval (fusion + boost) | `PASS` | Dual-evidence score boosted `0.68` → `0.887` |
| Citation validation | `PASS` | Stripped fabricated `[S9]` and `ghost.pdf`, kept `[S1]` |
| No-context handling | `PASS` | Returned `INSUFFICIENT_CONTEXT_ANSWER` after `min_len=3` fix |
| Real Neo4j unavailable fallback | `PASS` | Unreachable `127.0.0.1:17687` fell back to Vector RAG (`3,975.13 ms`) |
| Graph deletion + orphan cleanup | `PASS` | Deleted `1` doc, `1` chunk, `1` rel, `1` orphan entity (`Northstar Labs`); preserved shared `Orion`, `pgvector`, and User B |

### 3. Tenant-Isolation Verification (`scripts/verify_phase12_acceptance.py`, exit `0`)

| Security Check | Result |
|---|---|
| User A cannot retrieve User B graph data | `PASS` |
| Identical entity names (`"Orion"`) remain isolated | `PASS` |
| Graph Explorer respects tenant ownership | `PASS` |
| PostgreSQL RLS re-validation remains mandatory (revoked/deleted doc dropped) | `PASS` |
| Disabled users rejected before Neo4j/LLM access | `PASS` |

---

## C. Entity & Relationship Extraction Quality (`qwen2.5:1.5b`, `n=5` synthetic gold-labeled chunks)

Every accepted entity passed chunk-text grounding (`provenance_grounded: true` for `5/5` samples).

| Metric | TP | FP | FN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|
| **Entities (micro)** | `6` | `0` | `12` | **`1.000`** | **`0.333`** | **`0.500`** |
| **Relationships (micro)** | `1` | `0` | `7` | **`1.000`** | **`0.125`** | **`0.222`** |

- **Extraction latency (`n=5`, CPU-only):** median **`13,135.78 ms`**, P95 **`30,771.83 ms`**, min `10,785.79 ms`, max `30,771.83 ms`.
- **Unsupported / hallucinated facts:** `0` (`FP = 0`).
- **Missing entities / recall bottleneck:** Small CPU-only `qwen2.5:1.5b` is overly conservative — typically extracting only 1 primary entity per sentence (e.g., missing `pgvector`, `postgresql`, `docker`, `streamlit`, `austin`, `bangalore`), which prevents relationship extraction (`7/8` missed because both endpoints must exist).

---

## D. Separated Performance & Cypher `PROFILE` Results (`n=20` per query per scale)

Measured on Windows CPU-only (`16 GB RAM`, `Intel Core 5 210H`, Docker Desktop WSL2, `mka-neo4j-community` `849.2 MiB / 1.25 GiB`).

| Scale | Query | Neo4j Server (med / P95) | Bolt Overhead (med / P95) | Client Total (med / P95) | `PROFILE` `dbHits` | Top Operator |
|---|---|---|---|---|---|---|
| **100** | `find_entities` | `2.0` / `8.0 ms` | `35.96` / `59.81 ms` | `39.96` / `61.81 ms` | `302` | `NodeByLabelScan` |
| **100** | `traverse_1hop` | `1.5` / `2.0 ms` | `41.70` / `61.12 ms` | `42.20` / `61.12 ms` | — | — |
| **100** | `traverse_2hop` | `2.0` / `3.0 ms` | `39.02` / `57.09 ms` | `41.02` / `59.09 ms` | `196` | `Filter` / `Top` |
| **1,000** | `find_entities` | `2.0` / `2.0 ms` | `36.80` / `51.61 ms` | `38.70` / `53.61 ms` | `3,002` | `NodeByLabelScan` |
| **1,000** | `traverse_1hop` | `2.0` / `2.0 ms` | `45.81` / `56.08 ms` | `46.81` / `57.08 ms` | — | — |
| **1,000** | `traverse_2hop` | `2.0` / `2.0 ms` | `39.96` / `53.37 ms` | `42.21` / `54.37 ms` | `1,096` | `Filter` / `Top` |
| **10,000** | `find_entities` | `5.0` / `6.0 ms` | `31.02` / `42.76 ms` | `36.02` / `46.76 ms` | `30,002` | `NodeByLabelScan` |
| **10,000** | `traverse_1hop` | `1.0` / `3.0 ms` | `34.13` / `44.61 ms` | `34.64` / `46.61 ms` | — | — |
| **10,000** | `traverse_2hop` | `2.0` / `2.0 ms` | `6.76` / `39.00 ms` | `8.76` / `41.00 ms` | `10,096` | `Filter` / `Top` |

- **Separated Complete RAG Latency Reference (Phase 11 + Phase 12):**
  - Embedding cache hit: `0.0032 ms` (Phase 11 verified)
  - Entity resolution (10 ent / 9 rel): `0.069 ms` med / `0.139 ms` P95
  - Neo4j server Cypher execution: `1–5 ms` med (Bolt/WSL2 round-trip adds `7–46 ms`)
  - Vector remote PostgREST RPC (TTL reused): `~261 ms` med (Phase 11 verified)
  - Local Ollama extraction (CPU-only): `13.1 s` med / `30.8 s` P95 (`n=5`)
- **Evidence-Based Profiling Observations (No Speculative Rewrites Applied):**
  1. `find_entities` scales `dbHits` linearly (`302` → `3,002` → `30,002`) because `CONTAINS` triggers `NodeByLabelScan` instead of an index seek; a Neo4j full-text index post-filtered by `user_id` is warranted only if a tenant exceeds tens of thousands of entities.
  2. `traverse_2hop` scales `dbHits` (`196` → `1,096` → `10,096`) because `MATCH` constrains `neighbor` label/user alongside `start.entity_id IN $entity_ids`; keep on the future optimization backlog once real tenant graphs grow large.
  3. On Windows Docker Desktop, Bolt/WSL2 round-trip overhead (`~31–46 ms`) is **6–20× larger** than Neo4j server execution (`1–5 ms`).

---

## E. Git, Credential & ₹0 Policy Audit

| Check | Status | Details |
|---|---|---|
| Active branch | `feature/phase-12-hybrid-graphrag` | Uncommitted local changes only; no commit/push/merge/rebase |
| `.git/config` `remote.origin.url` | **ACTION REQUIRED** | **Plaintext GitHub PAT is STILL embedded** in `origin` URL (never printed); `credential.helper=manager` is already configured |
| Tracked secret files in Git history | `CLEAN` | `[]` (`.env`, `.env.local`, `secrets.toml`, `*.pem`, `*.key` never tracked) |
| Secret tokens in `git log --all -p` | `CLEAN` | `{}` (`0` high-confidence PAT/API-key/JWT matches) |
| ₹0 / Free-First policy | `PASS` | `0` paid APIs/DBs/billing/Redis/LangChain/LlamaIndex; `create_llm_service()` defaults strictly to local `"ollama"` with no automatic paid fallback |

> **Required User Action Before Any Remote Git Operation:** Revoke the embedded GitHub PAT in GitHub Developer Settings, then remove it from local `.git/config` (`git remote set-url origin https://github.com/mayur3795/rag-knowledge-assistant.git`) and authenticate via Git Credential Manager (`manager`). Do **not** pull/merge from `origin/main` (previously observed compromised at `4bbc151`).

---

## F. Remaining Limitations & Portfolio Readiness Verdict

1. **Git credential hygiene (Action Required):** Embedded PAT in `.git/config` must be rotated and removed before pushing.
2. **CPU-only `qwen2.5:1.5b` extraction recall:** High precision (`1.000`) but low recall (`0.333` entities, `0.125` relationships) and slow latency (`13.1 s` med).
3. **`NodeByLabelScan` in `find_entities` and `dbHits` growth in `traverse_2hop`:** Fast in absolute server time (`1–5 ms` at `10K` entities), linear `dbHits` growth documented for future scale.
4. **Neo4j Community Edition RBAC:** Single default database; relies on 4-layer defense-in-depth + mandatory PostgreSQL RLS re-validation.
5. **Cloud deployment:** Streamlit Community Cloud uses Vector RAG fallback when local Neo4j is absent.

**Portfolio Readiness Verdict:** **READY FOR LOCAL PORTFOLIO DEMO** (with documented `qwen2.5:1.5b` recall and Neo4j Community caveats), **PENDING PAT rotation/removal before any remote push**.
