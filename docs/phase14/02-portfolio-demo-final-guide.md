# Phase 14 — Stage 14.4: Final 5-Minute Portfolio Demo Guide

Uses **strictly synthetic data** (`demo/` files + `demo_portfolio_user` graph prefix). Never modifies real user documents.

## Setup (Before Presenting)
```powershell
docker compose -f docker-compose.neo4j.yml up -d
.\.venv\Scripts\python.exe scripts/demo_graphrag_seed.py --setup
.\.venv\Scripts\python.exe -m streamlit run app.py --server.port 8501 --server.headless true
```

## 5-Minute Demo Script

| Time | Demo | Action | Talking Point |
|---|---|---|---|
| `0:00` | **Demo 1 — Ingestion** | Upload `demo/company_policy.pdf` & `demo/technical_documentation.pdf` | In-memory PyMuPDF, 384-d CPU embeddings, PG commit first, non-blocking sequential Neo4j graph indexing |
| `1:00` | **Demo 2 — Vector RAG** | Select `Vector RAG`; ask *"How many days per week can employees work remotely after onboarding?"* | `pgvector` HNSW cosine match, **3 days per week**, verified `[S1]` citation & `Open Source ↗` RLS line viewer |
| `2:00` | **Demo 3 — Graph RAG** | Select `Graph RAG`; ask *"How does Orion Search Engine connect to PostgreSQL?"* | Parameterized Cypher 2-hop path `Orion Search Engine-[USES]->pgvector-[DEPENDS_ON]->PostgreSQL` |
| `3:00` | **Demo 4 — Hybrid GraphRAG** | Select `Hybrid GraphRAG`; ask *"Who built Orion Search Engine and what indexing technology does it use?"* | Fuses Vector + Graph evidence, dual-evidence `+0.08` boost, preserves `SHARES_ENTITY` cross-doc bridge |
| `3:45` | **Demo 5 — Graph Explorer** | Open **Graph Explorer** tab; filter by Document & Entity Type | Tenant-scoped inline SVG graph, provenance tables; Neo4j Browser stays localhost-only |
| `4:30` | **Demo 6 — Security & Fallback** | Ask *"What is the fuel efficiency of quantum rockets on Mars?"*; optionally stop Neo4j (`docker compose -f docker-compose.neo4j.yml stop`) | `0 ms` LLM `no_context` refusal, citation stripping, and graceful automatic fallback to Vector RAG |

## Cleanup (After Presenting)
```powershell
.\.venv\Scripts\python.exe scripts/demo_graphrag_seed.py --cleanup
docker compose -f docker-compose.neo4j.yml start   # if stopped during Demo 6
```
Cleanup executes `MATCH (n) WHERE n.user_id = 'demo_portfolio_user' DETACH DELETE n` — never touches any other user's data.
