# Phase 13 — Stage 13.7: Portfolio Demo Guide (Reproducible, Synthetic Only)

## 1. Prerequisites
1. Local Python `.venv` configured (`requirements.txt`).
2. Local Docker running `mka-neo4j-community`:
   ```powershell
   docker compose -f docker-compose.neo4j.yml up -d
   ```
3. Local Ollama running with `qwen2.5:1.5b`:
   ```powershell
   ollama list
   ```
4. Seed the isolated synthetic portfolio demo graph (`demo_portfolio_user` — never touches real user data):
   ```powershell
   .\.venv\Scripts\python.exe scripts/demo_graphrag_seed.py --setup
   ```
5. Start the Streamlit app:
   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run app.py --server.port 8501 --server.headless true
   ```

## 2. Guided Demo Walkthrough (~5 Minutes)

### A. Document Management & Health
- Open **Sidebar → System Status → Check Full System Health**: verify `streamlit`, `embeddings`, `supabase_auth`, `ollama`, and `neo4j_graph` status indicators (zero secrets displayed).
- In **Upload & Manage Documents**, upload synthetic files from `demo/` (`company_policy.pdf`, `technical_documentation.pdf`) to show extraction, chunk count, embedding dimension (`384`), and optional non-blocking `Graph` status.

### B. Three Retrieval Modes (Sidebar Selector)
| Mode | Demo Question | Expected Highlight |
|---|---|---|
| **Vector RAG** | *"How many days per week can employees work remotely after onboarding?"* | Fast `pgvector` HNSW match, **3 days per week**, clickable `Open Source ↗` citation |
| **Graph RAG** | *"How does Orion Search Engine connect to PostgreSQL?"* | Multi-hop path `Orion Search Engine-[USES]->pgvector-[DEPENDS_ON]->PostgreSQL` |
| **Hybrid GraphRAG** | *"Who built Orion Search Engine and what indexing technology does it use?"* | Combines `company_policy.pdf` + `technical_documentation.pdf` with dual-evidence boost (`+0.08`) & `SHARES_ENTITY` bridge |
| **No-Context Safety** | *"What is the fuel efficiency of quantum rockets on Mars?"* | Short-circuits (`0 ms` LLM) with `INSUFFICIENT_CONTEXT_ANSWER` |

### C. Graph Explorer Tab
- Switch to **Graph Explorer** to display tenant-scoped nodes, edges, document filter, entity-type filter, inline SVG network diagram, and source provenance tables.
- Explain clearly that Neo4j Browser stays bound strictly to `127.0.0.1` and is never exposed publicly.

### D. Outage Fallback Demo (Optional)
- Stop Neo4j (`docker compose -f docker-compose.neo4j.yml stop`), ask a question in **Hybrid GraphRAG** mode, and show the graceful automatic fallback notice to **Vector RAG**. Restart with `docker compose -f docker-compose.neo4j.yml start`.

## 3. Cleanup
```powershell
.\.venv\Scripts\python.exe scripts/demo_graphrag_seed.py --cleanup
```
