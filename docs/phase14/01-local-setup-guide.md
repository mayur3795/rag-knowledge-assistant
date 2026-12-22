# Phase 14 — Stage 14.2: Final Local Setup Guide (Windows + WSL2)

## 1. Prerequisites
- Windows 10/11 with WSL2 + Docker Desktop (for optional Neo4j GraphRAG)
- Python 3.12+
- Local Ollama (`https://ollama.com`)
- Free Supabase project (PostgreSQL + `pgvector`)

## 2. Step-by-Step Setup

### Step 1 — Python Virtual Environment
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Step 2 — Environment Variables (`.env`)
Copy safe placeholders from `.env.example` (**never commit `.env`**):
```powershell
Copy-Item .env.example .env
```

| Group | Variables | Required? |
|---|---|---|
| Core Supabase Auth/PostgREST | `SUPABASE_URL`, `SUPABASE_ANON_KEY` | **Required** |
| DB Migrations / Health CLI only | `SUPABASE_DB_HOST`, `SUPABASE_DB_PORT`, `SUPABASE_DB_NAME`, `SUPABASE_DB_USER`, `SUPABASE_DB_PASSWORD`, `SUPABASE_DB_SSLMODE=require` | Required for migrations |
| Local Embeddings | `EMBEDDING_MODEL_NAME`, `MODEL_CACHE_DIR` | Defaults provided |
| Local LLM (₹0 Default) | `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_MODEL=qwen2.5:1.5b` | **Required for local Q&A** |
| Optional Local Neo4j GraphRAG | `GRAPH_RAG_ENABLED=true`, `NEO4J_URI=bolt://127.0.0.1:7687`, `NEO4J_USER=neo4j`, `NEO4J_PASSWORD=<strong-local-password>`, `NEO4J_DATABASE=neo4j` | Optional (Vector fallback active if omitted) |
| Optional Cloud Free-Tier Demo | `GROQ_API_KEY`, `GROQ_MODEL`, `GEMINI_API_KEY`, `GEMINI_MODEL` | Optional only; never auto-selected |
| Optional E2E Test Accounts | `TEST_USER_A_EMAIL`, `TEST_USER_A_PASSWORD`, `TEST_USER_B_EMAIL`, `TEST_USER_B_PASSWORD` | Optional for live E2E scripts |

### Step 3 — Supabase SQL Migrations
Apply in order via Supabase SQL Editor (non-destructive):
1. `migrations/001_auth_ownership_rls.sql`
2. `migrations/002_security_hardening.sql`
3. `migrations/003_batched_ingestion.sql`
4. `migrations/004_db_reliability.sql`
5. `migrations/005_phase11_query_perf.sql`

Verify:
```powershell
.\.venv\Scripts\python.exe scripts/test_supabase_connection.py
```

### Step 4 — Local Ollama
```powershell
ollama serve
ollama pull qwen2.5:1.5b
```

### Step 5 — Optional Local Neo4j Community Edition
```powershell
docker compose -f docker-compose.neo4j.yml up -d
docker ps --filter "name=mka-neo4j-community"
.\.venv\Scripts\python.exe scripts/verify_neo4j_graphrag.py
```
*(In WSL2 bash, the same `docker compose -f docker-compose.neo4j.yml up -d` command works directly.)*

### Step 6 — Start the Application
```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py --server.port 8501 --server.headless true
```
Open **http://localhost:8501** and click **Sidebar → System Status → Check Full System Health**.

## 3. Common Issues & Fixes
| Issue | Cause | Fix |
|---|---|---|
| `python-dotenv could not parse statement` | Stray quote in `.env` (e.g., `""` instead of `"`) | Fix unmatched quote on reported line number |
| `docker compose` fails reading `.env` | Malformed quote or missing `NEO4J_PASSWORD` | Fix `.env` syntax and ensure `NEO4J_PASSWORD` is set |
| Neo4j container unhealthy on boot | JVM warmup takes ~25–40 s | Wait 30 s and re-run `docker ps` |
| `Ollama unavailable` | `ollama serve` not running | Start `ollama serve` and confirm `ollama list` shows `qwen2.5:1.5b` |
| Slow first query (~25–50 s) | Cold PyTorch/`all-MiniLM-L6-v2` load | Normal once per server start (cached by `@st.cache_resource`) |
| `AppTest` timeout under heavy CPU | Concurrent Ollama extraction pegs CPU | Run `unittest` while Ollama is idle |
