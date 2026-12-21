# Mini Knowledge AI – RAG Assistant

A local-first, free-tier-friendly Python + Streamlit Retrieval-Augmented Generation (RAG) portfolio application backed by Supabase PostgreSQL (`pgvector`), local CPU embeddings (`all-MiniLM-L6-v2`), and local Ollama (`qwen2.5:1.5b`) inference.

## Project Purpose & Main Features

Mini Knowledge AI enables authenticated users to upload private PDF and UTF-8 TXT documents, automatically extract, clean, chunk, and embed text locally on CPU, and ask grounded questions with verified inline source citations and page references—with **zero paid APIs (`₹0` policy)** and **strict database-enforced multi-user isolation**.

- **Authentication & Role Management:** Supabase Auth (`Sign Up`, `Sign In`, `Sign Out`, automatic token refresh, `Reset Password`), server-authoritative `public.user_profiles` (`user` / `admin`), `60s` TTL remote session revalidation, and an admin-only User Management panel (with zero access to other users' private documents).
- **Database-Enforced Multi-Tenant Security:** User operations execute through Supabase PostgREST under the caller's Bearer JWT (`role = authenticated`) with PostgreSQL Row Level Security (`auth.uid()`), `SECURITY INVOKER` pgvector RPCs, `anon` denial (`401`/`403`/`42501`), and self-promotion prevention triggers.
- **Hardened Ingestion & Resource Caps:** Extension, size (`10 MB` default, `50 MB` RPC ceiling), and binary magic-byte checks; in-memory PyMuPDF PDF extraction (`<= 200` pages, `<= 500,000` chars); token-aware overlapping chunking (`~800` tokens, `120` overlap, `<= 2,000` chunks); duplicate `(file_name, file_size)` detection; and `100`-chunk batched ingestion with interrupted-upload cleanup.
- **Grounded RAG & Guardrails:** `pgvector` HNSW cosine similarity (`hnsw.iterative_scan = strict_order`, `Top-K = 3`, threshold `0.35`), `no_context` short-circuit (`0 ms` LLM), multi-line prompt-injection protection, XML-escaped context boundaries, `[S1]`/`[S2]` citation verification, fabricated citation rejection, centralized `AppError` taxonomy, and secret-redacted structured logging.

## Technology Stack

- **Language:** Python 3.12+
- **Web UI:** Streamlit (`1.68.0`)
- **Database & Vector Search:** Supabase PostgreSQL + `pgvector` (`0.8.2`, `vector(384)`, HNSW `vector_cosine_ops`)
- **Document Extraction:** PyMuPDF (`2.2`, strictly in-memory PDF stream) + UTF-8/BOM TXT decoding
- **Embeddings:** `sentence-transformers` (`6.3.0`) with `sentence-transformers/all-MiniLM-L6-v2` (local CPU, 384-d)
- **Local LLM:** Ollama (`qwen2.5:1.5b`, local CPU HTTP API `http://localhost:11434`)
- **HTTP, Config & Testing:** `requests`, `python-dotenv`, `psycopg[binary]` (migrations/CLI only), Python `unittest`

## Project Structure

```text
rag-knowledge-assistant/
├── demo/                            # Synthetic PDF/TXT demo corpus & expected Q&A guide
├── docs/                            # Architecture diagrams, security, benchmarks & demo docs
├── migrations/                      # Ordered SQL migrations (001–005) and rollbacks
├── scripts/                         # Connection, RLS, E2E, admin CLI, and benchmark scripts
├── src/
│   ├── config.py                    # .env validation, ResourceLimitsConfig, service_role guard
│   ├── database.py                  # SSL-enforced psycopg helper (CLI/migrations only)
│   ├── exceptions.py                # Centralized AppError hierarchy & bounded idempotent retries
│   ├── observability.py             # Secret-redacted structured logging, metrics & health checks
│   ├── models/                      # AuthSession, UserProfile, DocumentRecord, RetrievedChunk, RagResponse
│   ├── repositories/                # SupabaseRestClient, DocumentRepository, RetrievalRepository
│   └── services/                    # Auth, Extractor, TextProcessor, Chunking, Embedding, Ingestion, Retrieval, PromptGuard, Ollama, Rag
├── tests/                           # Automated unit, security, UI, error & resource tests
├── app.py                           # Streamlit application entry point
├── requirements.txt                 # Minimal direct dependencies
├── .env.example                     # Safe placeholder environment template
└── .gitignore                       # Excludes .env, .venv, .cache, restricted scripts & binaries
```

## Architecture, RAG Workflow & Security

Detailed documentation and Mermaid diagrams are available in:
- [Project Overview](docs/project-overview.md) & [System Architecture](docs/system-architecture.md)
- [Data Flow (Ingestion, RAG & Error Recovery)](docs/data-flow.md) & [RAG Pipeline](docs/rag-pipeline.md)
- [Database Design](docs/database-design.md) & [Security Architecture](docs/security-architecture.md)
- [Performance Summary](docs/performance-summary.md) & [Complete Benchmark](docs/performance-benchmark.md)
- [Demo Guide](docs/demo-guide.md) & [Interview Preparation](docs/interview-preparation.md)
- [Phase 10 Final Report](docs/phase-10-final-report.md) & [Phase 11 Performance Report](docs/phase-11-performance-report.md)
- [Free Cloud Portfolio Deployment (Streamlit Community Cloud)](docs/streamlit-cloud-deployment.md)

## Local Installation & Setup

### 1. Python Environment

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Environment Configuration

Copy `.env.example` to `.env` (never commit `.env`):

```powershell
Copy-Item .env.example .env
```

Set your Supabase PostgreSQL and Auth/PostgREST values in `.env`:
- `SUPABASE_DB_HOST`, `SUPABASE_DB_PORT`, `SUPABASE_DB_NAME`, `SUPABASE_DB_USER`, `SUPABASE_DB_PASSWORD`, `SUPABASE_DB_SSLMODE=require` (server-side migrations/health checks/admin CLI only)
- `SUPABASE_URL`, `SUPABASE_ANON_KEY` (publishable/anon key only—never `service_role`)
- Optional `TEST_USER_A_EMAIL`, `TEST_USER_A_PASSWORD`, `TEST_USER_B_EMAIL`, `TEST_USER_B_PASSWORD` for running live E2E verification scripts

### 3. Supabase Database Setup

Apply the ordered, non-destructive SQL migrations in Supabase SQL Editor (or via SSL `psycopg`):
1. `migrations/001_auth_ownership_rls.sql`
2. `migrations/002_security_hardening.sql`
3. `migrations/003_batched_ingestion.sql`
4. `migrations/004_db_reliability.sql`
5. `migrations/005_phase11_query_perf.sql`

Verify connectivity and `pgvector` schema:

```powershell
.\.venv\Scripts\python.exe scripts/test_supabase_connection.py
```

*(Optional) Promote an existing verified user to `admin` server-side:*

```powershell
.\.venv\Scripts\python.exe scripts/promote_admin.py --email user@example.com --role admin
```

### 4. Local Ollama Setup

```powershell
ollama serve
ollama pull qwen2.5:1.5b
```

## Running the Application & Portfolio Demo

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py --server.port 8501 --server.headless true
```

Open **http://localhost:8501** and follow [docs/demo-guide.md](docs/demo-guide.md) using the synthetic documents and questions in `demo/`.

## Executing Tests & Live Verification

```powershell
# 1. Automated offline unit, security, resource, error, and UI tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 2. Live Supabase PostgreSQL & pgvector check (read-only)
.\.venv\Scripts\python.exe scripts/test_supabase_connection.py

# 3. Live PostgreSQL RLS & privilege-escalation suite (rolled-back transaction)
.\.venv\Scripts\python.exe scripts/verify_rls_db.py

# 4. Live two-user Auth + PostgREST + Ollama RAG E2E verification
.\.venv\Scripts\python.exe scripts/verify_e2e_phase8_auth.py

# 5. Live authenticated single-user ingestion / retrieval / RAG checks
.\.venv\Scripts\python.exe scripts/verify_e2e_ingestion.py
.\.venv\Scripts\python.exe scripts/verify_e2e_retrieval.py
.\.venv\Scripts\python.exe scripts/verify_e2e_rag.py

# 6. Live RAG latency & memory benchmark
.\.venv\Scripts\python.exe scripts/benchmark_rag.py
.\.venv\Scripts\python.exe scripts/benchmark_phase11.py --mode micro
```

## Known Limitations

- **Local Ollama Prerequisite:** Live answer generation requires Ollama running locally (`ollama serve`) with `qwen2.5:1.5b` pulled. When unavailable, ingestion and retrieval still function and chat reports an actionable recovery message.
- **CPU Inference Latency:** On 16 GB RAM CPU-only hardware, `qwen2.5:1.5b` generation takes ~2.5s–19s depending on prompt length, and cold PyTorch/`all-MiniLM-L6-v2` loading takes ~23s–50s once per server process (amortized by `@st.cache_resource`).
- **Scanned / Image-Only PDFs:** OCR is intentionally excluded; PDFs without an extractable text layer raise `NoExtractableTextError`.
- **Duplicate Detection Scope:** Checks `(file_name, file_size)` for completed records rather than full-file SHA-256 in the database schema.
- **Similarity Threshold Baseline:** `RETRIEVAL_SIMILARITY_THRESHOLD=0.35` is an initial experimental baseline tunable per domain.
- **Rate Limiting:** Streamlit relies on Supabase Auth's built-in rate limits rather than a custom reverse-proxy rate limiter.
