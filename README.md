# Mini Knowledge AI — Hybrid GraphRAG Assistant

A **local-first, ₹0-policy** multi-user Python + Streamlit **Hybrid GraphRAG** portfolio application combining **Supabase PostgreSQL (`pgvector` HNSW)** as the single source of truth with an optional derived **Neo4j Community Edition** knowledge graph, local CPU embeddings (`all-MiniLM-L6-v2`), and local **Ollama (`qwen2.5:1.5b`)** inference.

> **Status:** **FROZEN — Portfolio-Ready Locally** (`175/175` automated tests passing, live Neo4j & Ollama verified, documented limitations below).

---

## Problem Statement

Plain LLMs hallucinate on private documents and cannot enforce per-user access control. Plain vector RAG improves grounding, but struggles with **multi-hop reasoning** and **cross-document entity connections**. **Mini Knowledge AI** solves both by combining database-enforced **PostgreSQL RLS + `pgvector` HNSW** with an optional **Neo4j Community** knowledge graph, strict source-chunk provenance, and automated citation verification — all at **₹0 cost**.

## Key Features

- **Multi-User Auth & Role Management:** Supabase Auth (`Sign Up`, `Sign In`, `Sign Out`, token refresh, `Reset Password`), server-authoritative `public.user_profiles` (`user` / `admin`), `60s` TTL session revalidation, and cookie-backed refresh persistence (`streamlit-cookies-controller`).
- **Database-Enforced Multi-Tenant Security:** PostgREST calls under caller Bearer JWT (`role = authenticated`), PostgreSQL Row Level Security (`auth.uid()`), `SECURITY INVOKER` RPCs, and mandatory PostgreSQL RLS re-validation on every graph hit.
- **Hardened Ingestion Pipeline:** PDF/TXT magic-byte & size validation, in-memory PyMuPDF extraction (`<= 200` pages), overlapping chunking, batched persistence (`100` chunks/batch), multi-file batch upload with auto-clear, and non-blocking sequential Neo4j graph indexing.
- **Three Retrieval Modes (Sidebar Selector):**
  - **Vector RAG** (`vector`, default): Fast `pgvector` HNSW cosine search (`hnsw.iterative_scan = strict_order`, `Top-K = 3`, threshold `0.35`).
  - **Graph RAG** (`graph`): Bounded 1–3 hop parameterized Cypher traversal + cross-document bridge lookup (`SHARES_ENTITY`).
  - **Hybrid GraphRAG** (`hybrid`): Vector + Graph fusion, deduplication, dual-evidence boost (`+0.08`), and automatic **Vector RAG fallback** when Neo4j is offline.
- **Grounded Answers & Guardrails:** Multi-line prompt-injection protection, XML-escaped `<retrieved_documents>` / `<graph_relationships>` boundaries, `[S1]`/`[S2]` citation verification, fabricated filename stripping, `no_context` short-circuit (`0 ms` LLM), and clickable `Open Source ↗` RLS line viewer.
- **Graph Explorer Tab:** Tenant-scoped inline SVG knowledge graph visualization with document and entity-type filters (Neo4j Browser stays bound strictly to `127.0.0.1` and is never exposed publicly).

## Architecture Overview

```mermaid
flowchart TB
    U[Authenticated User] --> UI[Streamlit UI + Graph Explorer]
    UI --> AUTH[Supabase Auth + 60s TTL + RLS]
    UI --> ING[IngestionService]
    UI --> RAG[RagService]
    ING --> PG[(Supabase PostgreSQL<br/>pgvector HNSW Source of Truth)]
    ING -. non-blocking .-> EXT[Ollama qwen2.5:1.5b<br/>JSON Extraction + Grounding]
    EXT --> NEO[(Neo4j Community 5.26.2<br/>127.0.0.1:7687 Derived Graph)]
    RAG --> RET[RetrievalService]
    RET --> PG
    RET --> NEO
    NEO -->|RLS Re-Validation| PG
    RET --> FUSE[Evidence Fusion + Prompt Guard]
    FUSE --> LLM[Local Ollama qwen2.5:1.5b]
    LLM --> CITE[Citation Validator]
    CITE --> UI
```

## Technology Stack

| Layer | Technology | Cost Policy |
|---|---|---|
| UI | Streamlit (`1.68.0`), inline SVG Graph Explorer | Open source (₹0) |
| Auth & Primary DB | Supabase Free PostgreSQL + `pgvector` (`0.8.2`, HNSW `vector(384)`) | Free tier (₹0) |
| Derived Graph DB | Neo4j Community Edition (`5.26.2-community`, local Docker) | Self-hosted (₹0) |
| Embeddings | `sentence-transformers/all-MiniLM-L6-v2` (local CPU, 384-d) | Local CPU (₹0) |
| Local LLM | Ollama (`qwen2.5:1.5b`, default; no paid fallback) | Local CPU (₹0) |
| Extraction & Tests | PyMuPDF, Pydantic, `psycopg[binary]`, Python `unittest` | Open source (₹0) |

## Screenshots

- Live Streamlit dark-indigo interface (Sign In, Chat with verified citations & latency metrics, Upload & Manage Documents, Source Viewer, and Graph Explorer) — see [docs/phase14/02-portfolio-demo-final-guide.md](docs/phase14/02-portfolio-demo-final-guide.md) to launch and capture updated Graph Explorer screenshots locally. *(Cloud Vector-only demo: `https://smart-knowledge-ai.streamlit.app`.)*

## Vector RAG vs. Graph RAG vs. Hybrid GraphRAG

- **Vector RAG** finds semantically similar chunks quickly via `pgvector` HNSW cosine search and works identically on Streamlit Community Cloud without Docker.
- **Graph RAG** executes bounded (`1–3` hop) parameterized Cypher queries anchored by unique `entity_id` indexes, discovering multi-hop chains (`Orion -[USES]-> pgvector -[DEPENDS_ON]-> PostgreSQL`) and cross-document bridges (`SHARES_ENTITY`).
- **Hybrid GraphRAG** combines both, deduplicates by `(document_id, chunk_index)`, boosts dual-supported chunks by `+0.08`, and degrades gracefully to Vector RAG whenever Neo4j is unreachable.

## Authentication & Security

- **Zero LLM-generated Cypher:** Ollama emits JSON only; Pydantic validates enums, domain/range guards block invalid edges (`WORKS_AT`: `PERSON -> ORGANIZATION`), Python grounds every entity against source chunk text, and deterministic code runs parameterized Cypher.
- **4-Layer Neo4j Community Multi-Tenancy:** (1) Supabase Auth + disabled-user blocking, (2) SHA-256 tenant-scoped `entity_id` (`user_id | type | normalized_name`), (3) `$user_id` enforced on every node/relationship traversal, (4) mandatory PostgreSQL RLS re-validation before returning chunk text.
- **Secret Handling:** Passwords/keys live solely in ignored `.env`; `GraphConfig` redacts secrets in `__str__`/`repr`. Static secret scans returned `0` hits across tracked/untracked project files and Git history.
- **Pending Manual Action:** An embedded plaintext GitHub PAT was detected in local `.git/config` `remote.origin.url` (value never printed). Revoke it on GitHub and clean `origin` with `git remote set-url origin https://github.com/mayur3795/rag-knowledge-assistant.git` before any remote Git operation.

## Measured Performance Highlights (Windows CPU-Only, `16 GB RAM`, WSL2)

- **Embedding LRU Cache (Phase 11):** Warm repeated query `9.64 ms` → **`0.0032 ms`** (`3,013×` faster)
- **Entity Resolution (`n=100`):** **`0.069 ms`** median / `0.139 ms` P95 (10 entities, 9 relationships)
- **Vector PostgREST RPC (TTL reused, Phase 11):** `782.1 ms` → **`261.1 ms`** (`3.0×` faster)
- **Neo4j `PROFILE` Optimization (Phase 13 start-node anchoring):** `traverse_2hop` `dbHits` reduced **`192` → `162`** (`100`), **`1,092` → `1,062`** (`1K`), and **`93` → `63` (`-32.3%`)** at `10,000` entities
- **Separated Neo4j Latency (`n=20`):** Server execution **`1–5 ms`** median; Docker Desktop WSL2/Bolt round-trip overhead **`6.76–45.81 ms`** median (`6–20×` larger than server time)
- **Neo4j Container Memory:** `887.6 MiB / 1.25 GiB` (`69.34%` at steady state)

## Extraction Quality Evaluation (30-Chunk Gold Dataset, `qwen2.5:1.5b`)

Measured on unmodified [tests/fixtures/graphrag_gold_dataset.json](tests/fixtures/graphrag_gold_dataset.json) (`30` synthetic chunks, `94` expected entities, `60` expected relationships):

| Metric | Phase 12 Baseline | Phase 13 Improved | Delta |
|---|---|---|---|
| **Entity P / R / F1 (micro)** | `0.921` / `0.372` / `0.530` | `0.828` / `0.819` / **`0.824`** | **`+0.294` F1** |
| **Relationship P / R / F1 (micro)** | `0.125` / `0.017` / `0.029` | `0.388` / `0.317` / **`0.349`** | **`+0.320` F1 (12×)** |
| **Provenance Grounding Rate** | `1.000` | **`1.000`** | Preserved `100%` |
| **Unsupported Trap Relationships** | `0` | **`0`** | Preserved `0` |
| **Latency (median / P95)** | `9.29 s` / `15.14 s` | `18.34 s` / `27.32 s` | `+9.05 s` med |

## Installation, Configuration & Running Locally

Full step-by-step instructions (including troubleshooting) are in [docs/phase14/01-local-setup-guide.md](docs/phase14/01-local-setup-guide.md).

```powershell
# 1. Create virtual environment & install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Copy safe placeholders to .env (never commit .env)
Copy-Item .env.example .env

# 3. Apply Supabase SQL migrations 001–005 in order, then verify
.\.venv\Scripts\python.exe scripts/test_supabase_connection.py

# 4. Start local Ollama & pull default CPU model
ollama serve
ollama pull qwen2.5:1.5b

# 5. (Optional) Start local Neo4j Community Edition (127.0.0.1 only)
docker compose -f docker-compose.neo4j.yml up -d

# 6. Run Streamlit application
.\.venv\Scripts\python.exe -m streamlit run app.py --server.port 8501 --server.headless true
```

## Running Tests & Portfolio Demo

```powershell
# Full automated test suite (175/175 passing)
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v

# Live Neo4j schema, multi-hop, isolation, injection & orphan-deletion check
.\.venv\Scripts\python.exe scripts/verify_neo4j_graphrag.py

# Seed & clean up isolated synthetic demo graph (demo_portfolio_user)
.\.venv\Scripts\python.exe scripts/demo_graphrag_seed.py --setup
.\.venv\Scripts\python.exe scripts/demo_graphrag_seed.py --cleanup
```

Follow the 5-minute walkthrough in [docs/phase14/02-portfolio-demo-final-guide.md](docs/phase14/02-portfolio-demo-final-guide.md).

## Project Structure

```text
rag-knowledge-assistant/
├── app.py                           # Streamlit UI, auth reconciliation, Graph Explorer SVG
├── docker-compose.neo4j.yml         # Pinned Neo4j 5.26.2-community (127.0.0.1 only)
├── demo/                            # Synthetic PDF/TXT demo corpus
├── migrations/                      # Ordered SQL migrations 001–005 & rollbacks
├── scripts/                         # Verification, demo seed/cleanup, eval & benchmarks
├── src/
│   ├── graph/                       # 13-module Hybrid GraphRAG package (lazy __init__)
│   ├── models/                      # Auth, Document, Retrieval, RAG dataclasses
│   ├── repositories/                # Supabase PostgREST / pgvector repositories
│   └── services/                    # Auth, Ingestion, Embedding, Retrieval, LLM, RAG
├── tests/                           # 175 unit, consistency, security & UI tests + fixtures
└── docs/                            # Phase 10–14, GraphRAG guides & FINAL-PROJECT-ACCEPTANCE.md
```

## Documentation Index

- **[Final Project Acceptance Report](docs/FINAL-PROJECT-ACCEPTANCE.md)**
- **Phase 14 Portfolio Package:** [Local Setup](docs/phase14/01-local-setup-guide.md) | [5-Min Demo Guide](docs/phase14/02-portfolio-demo-final-guide.md) | [Extraction Review](docs/phase14/03-extraction-quality-final-review.md) | [Security Review](docs/phase14/04-security-final-review.md) | [Final Validation](docs/phase14/05-final-validation.md) | [Project Overview](docs/phase14/06-project-overview.md) | [Technical Walkthrough](docs/phase14/07-technical-walkthrough.md) | [Portfolio Summary](docs/phase14/08-portfolio-summary.md) | [Freeze Checklist](docs/phase14/09-project-freeze-checklist.md)
- **Phase 13 Deep Dives:** [Architecture Explanation](docs/phase13/07-architecture-explanation.md) | [32 Interview Q&As](docs/phase13/08-interview-preparation.md) | [Extraction Report](docs/phase13/02-graphrag-extraction-quality.md) | [Performance & `PROFILE`](docs/phase13/03-graphrag-performance.md)
- **Phase 12 GraphRAG Guides:** [docs/graphrag/phase-12-final-report.md](docs/graphrag/phase-12-final-report.md) (`00`–`11`)
- **Historical:** [Phase 10 Final Report](docs/phase-10-final-report.md) | [Phase 11 Performance Report](docs/phase-11-performance-report.md) | [Streamlit Cloud Deployment](docs/streamlit-cloud-deployment.md)

## Known Limitations

- **CPU-Only `qwen2.5:1.5b` Extraction:** Relationship F1 is `0.349` (`61.2%` strict triple mismatch) at `18.34 s` median latency — hence non-blocking sequential indexing capped at 30 chunks/doc.
- **Neo4j Community Edition RBAC:** Single default database; relies on 4-layer application enforcement + mandatory PostgreSQL RLS re-validation.
- **`find_entities` `CONTAINS` Scan:** Linear `NodeByLabelScan` (`dbHits` grows with entity count; server time stays `2–5 ms` up to `10K` entities).
- **Cloud Demo:** Streamlit Community Cloud omits local Docker Neo4j and automatically runs Vector RAG fallback.
- **No OCR:** Image-only/scanned PDFs raise `NoExtractableTextError`.
- **Git Credential Cleanup:** Manual revocation of the embedded PAT in local `.git/config` is required before any remote Git operation.

## ₹0 / Local-First Policy

No paid LLM APIs, no paid vector/graph databases, no Redis/Kafka/Kubernetes, no LangChain/LlamaIndex, and **no automatic fallback to any paid service**. `create_llm_service()` defaults strictly to local `"ollama"`.

## Future Improvement Ideas

- Background async task queue for non-blocking graph extraction on large documents.
- Larger local extraction model (e.g., 7B–8B quantized) when GPU/more RAM is available.
- Neo4j full-text index on `normalized_name` (post-filtered by `user_id`) if tenant graphs pass ~50K entities.
- Database-level SHA-256 content-hash deduplication beyond `(file_name, file_size)`.
