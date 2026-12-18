# Mini Knowledge AI – RAG Assistant

A local-first, free-tier-friendly Python + Streamlit Retrieval-Augmented Generation (RAG) portfolio application backed by Supabase PostgreSQL (`pgvector`) and local CPU embeddings (`all-MiniLM-L6-v2`).

## Current Status

**Phase 9 Complete — Production Readiness & Application Hardening**
- Supabase Auth (sign up, sign in, sign out, session refresh, password reset) with server-authoritative `public.user_profiles` (`user` / `admin` roles) and TTL remote revalidation.
- Database-enforced multi-user document and vector chunk isolation via PostgreSQL Row Level Security (`auth.uid()`), PostgREST user JWT execution, composite/HNSW indexes, offset pagination, `100`-chunk batched ingestion with interrupted-upload cleanup, and `SECURITY INVOKER` pgvector RPCs (`ingest_document_with_chunks`, `match_document_chunks`, `list_user_documents`, `cleanup_stale_processing_documents`).
- PDF & TXT upload validation (executable/binary signature blocking, 200-page / 500k-char limits), chunking, local `all-MiniLM-L6-v2` (384-d CPU) embeddings, local Ollama (`qwen2.5:1.5b`) RAG answers, citation validation, multi-line prompt-injection protection, centralized `AppError` taxonomy, structured secret-redacted observability, and isolated Streamlit UI.

## Architecture Overview

See [docs/architecture.md](docs/architecture.md), [docs/llm-integration.md](docs/llm-integration.md), [docs/authentication-security.md](docs/authentication-security.md), [docs/production-readiness-report.md](docs/production-readiness-report.md), [docs/deployment-readiness.md](docs/deployment-readiness.md), and [docs/performance-benchmark.md](docs/performance-benchmark.md) for architecture, security, operations, and benchmark results.

```text
Minimal-Rag-system/
├── .venv/                           # Local Python 3.12+ virtual environment
├── .cache/models/                   # Local HuggingFace/SentenceTransformer model cache (git-ignored)
├── docs/
│   ├── architecture.md              # Pipeline architecture, retrieval, & security notes
│   ├── llm-integration.md           # Local Ollama setup, prompt guard, & citation flow
│   └── performance-optimization.md  # Bottleneck analysis & before/after benchmarks
├── scripts/
│   ├── __init__.py
│   ├── benchmark_rag.py             # Latency & memory benchmark script
│   ├── test_supabase_connection.py  # Read-only Supabase & pgvector health check
│   ├── verify_e2e_ingestion.py      # Live synthetic PDF end-to-end ingestion check
│   ├── verify_e2e_retrieval.py      # Live semantic search & HNSW query-plan check
│   └── verify_e2e_rag.py            # Live E2E RAG pipeline verification
├── src/
│   ├── __init__.py
│   ├── config.py                    # Server-side .env configuration loader & validator
│   ├── database.py                  # SSL-enforced psycopg 3 + reusable connection utilities
│   ├── models/
│   │   ├── __init__.py
│   │   ├── document.py              # Typed dataclasses for pages, chunks, records, results
│   │   ├── rag.py                   # OllamaHealthStatus, SourceCitation, RagResponse
│   │   └── retrieval.py             # Typed models & validators for semantic retrieval
│   ├── repositories/
│   │   ├── __init__.py
│   │   ├── document_repository.py   # Transactional pgvector persistence for documents & chunks
│   │   └── retrieval_repository.py  # Parameterized HNSW cosine similarity search
│   └── services/
│       ├── __init__.py
│       ├── document_extractor.py    # Validation & PyMuPDF / UTF-8 text extraction
│       ├── text_processor.py        # Non-destructive whitespace & newline normalization
│       ├── chunking_service.py      # Token-aware overlapping chunker with page metadata
│       ├── embedding_service.py     # Lazy-loaded, cached local CPU 384-d embeddings
│       ├── ingestion_service.py     # End-to-end ingestion orchestrator
│       ├── llm_service.py           # Local Ollama client & health/model checks
│       ├── prompt_guard.py          # Prompt-injection detection & untrusted chunk sanitization
│       ├── rag_service.py           # Grounded RAG orchestrator & citation validator
│       └── retrieval_service.py     # Top-K semantic search & threshold filtering service
├── tests/                           # Automated unit, security, & UI tests (unittest)
├── app.py                           # Streamlit RAG chat + document upload UI
├── requirements.txt                 # Python dependencies
├── .env.example                     # Safe environment variable template
├── .gitignore                       # Ignores .env, .venv, caches, and IDE artifacts
└── README.md                        # Project documentation
```

## Technology Stack

- **Language**: Python 3.12+
- **UI**: Streamlit (`1.68.0`)
- **PDF Extraction**: PyMuPDF (`2.2`)
- **Embeddings**: `sentence-transformers` (`6.3.0`) with `all-MiniLM-L6-v2` (local CPU, 384 dimensions)
- **Local LLM**: Ollama `0.40.23` (`qwen2.5:1.5b`, `986 MB`, local CPU inference via `http://localhost:11434`)
- **Database**: Supabase PostgreSQL + `pgvector` (`psycopg[binary]`, `pgvector`)
- **Configuration & Testing**: `python-dotenv`, `requests`, Python `unittest`

## Prerequisites

- Python 3.12+ installed
- A Supabase project (Free tier) with `pgvector` enabled and `public.documents` / `public.document_chunks` tables created (with `embedding VECTOR(384)` and RLS enabled)

## Environment Setup & Dependency Installation

1. Create and verify the virtual environment (if not already present):
   ```powershell
   python -m venv .venv
   ```
2. Install dependencies using the virtual environment Python (works even if PowerShell script execution policy blocks `Activate.ps1`):
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. Configure `.env` from `.env.example` (never commit `.env`):
   ```powershell
   Copy-Item .env.example .env
   ```

## Supabase Configuration

Populate `.env` with your server-side Supabase PostgreSQL credentials:

```ini
SUPABASE_DB_HOST=your_supabase_db_host
SUPABASE_DB_PORT=5432
SUPABASE_DB_NAME=postgres
SUPABASE_DB_USER=postgres
SUPABASE_DB_PASSWORD=your_supabase_db_password
SUPABASE_DB_SSLMODE=require

# Supabase Auth & PostgREST (Phase 8 - never put service_role key here)
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_ANON_KEY=your_supabase_anon_publishable_key
SUPABASE_AUTH_TIMEOUT_SECONDS=15

EMBEDDING_MODEL_NAME=sentence-transformers/all-MiniLM-L6-v2
MODEL_CACHE_DIR=.cache/models
MAX_UPLOAD_SIZE_MB=10
RETRIEVAL_TOP_K=3
RETRIEVAL_SIMILARITY_THRESHOLD=0.35

OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5:1.5b
OLLAMA_TIMEOUT_SECONDS=60
OLLAMA_MAX_TOKENS=300
OLLAMA_TEMPERATURE=0.1
OLLAMA_NUM_CTX=2048
OLLAMA_KEEP_ALIVE=5m
RAG_MAX_CONTEXT_CHARS=3600
```

Verify connectivity and schema:

```powershell
.\.venv\Scripts\python.exe scripts/test_supabase_connection.py
```

> **Security Note:** Direct PostgreSQL connections using a privileged role (such as `postgres`) can bypass Row Level Security (RLS). Keep `.env` and `src/database.py` strictly server-side and never expose database credentials in client/UI state.

## Embedding Model Details

- **Model**: `sentence-transformers/all-MiniLM-L6-v2`
- **Inference**: Local CPU (`device="cpu"`), zero external/paid API calls
- **Output**: L2-normalized `384`-dimensional vectors validated for dimension and finite values
- **Caching**: Downloaded once to `MODEL_CACHE_DIR` (`.cache/models`) and cached in memory across batches and Streamlit reruns

## How Document Ingestion Works

1. **Validation & Extraction**: Checks extension (`.pdf`, `.txt`), file size (default 10 MB), content signatures, and extracts text page-by-page using PyMuPDF (from an isolated temporary directory) or UTF-8/UTF-8-BOM decoding.
2. **Preprocessing**: Normalizes line endings, removes null/control characters, and collapses excessive whitespace while preserving paragraphs, code, URLs, and mathematical expressions.
3. **Chunking**: Splits cleaned text into ~800-token chunks with ~120-token overlap using the `all-MiniLM-L6-v2` tokenizer without breaking words, tracking `chunk_index` and multi-page metadata (`page_numbers`, `start_page`, `end_page`).
4. **Embedding**: Generates normalized 384-d vectors in batches on CPU.
5. **Persistence**: Checks for duplicate `(file_name, file_size)` completed documents (unless re-ingestion is requested) and writes `public.documents` + `public.document_chunks` inside a single PostgreSQL transaction that rolls back cleanly on any failure.

## Running the Application

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

## Executing Tests & Verification

- **Run unit & UI tests (offline/mocked, 126 tests, no real Supabase credentials required):**
  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
- **Verify Supabase connectivity & schema (read-only):**
  ```powershell
  .\.venv\Scripts\python.exe scripts/test_supabase_connection.py
  ```
- **Run live PostgreSQL RLS & ownership verification (rolled-back transaction, 9/9 checks):**
  ```powershell
  .\.venv\Scripts\python.exe scripts/verify_rls_db.py
  ```
- **Run live two-user Supabase Auth + PostgREST + Ollama RAG E2E verification:**
  ```powershell
  .\.venv\Scripts\python.exe scripts/verify_e2e_phase8_auth.py
  ```
- **Run live end-to-end RAG verification & performance benchmark:**
  ```powershell
  .\.venv\Scripts\python.exe scripts/verify_e2e_rag.py
  .\.venv\Scripts\python.exe scripts/benchmark_rag.py
  ```

### Phase 9 Verification Summary

- **PASS:** `126/126` automated regression tests (`48.427s`), live PostgreSQL RLS (`9/9` checks via `scripts/verify_rls_db.py`), live two-user Auth + PostgREST + Ollama RAG E2E (`scripts/verify_e2e_phase8_auth.py`), multi-chunk RAG benchmark (`scripts/benchmark_rag.py`), Streamlit `/_stcore/health` (`200 ok`), Ollama `qwen2.5:1.5b` health check, clean database (`0` synthetic docs/chunks), and Git deferred (`Test-Path .git == False`). See [docs/final-acceptance-report.md](docs/final-acceptance-report.md).

## Known Limitations

- **Local Ollama Prerequisite**: Live answer generation requires [Ollama](https://ollama.com) installed and running locally with a pulled model (e.g., `ollama pull qwen2.5:1.5b`). Without Ollama running, ingestion and retrieval still work, and chat reports `Local LLM unavailable`.
- **Scanned / Image-Only PDFs**: OCR is not included; PDFs without an extractable text layer raise a clear error.
- **Duplicate Detection**: Duplicate detection checks `(file_name, file_size)` for completed records rather than full-file SHA-256 in the database schema (no schema modifications are made).
- **Similarity Threshold Tuning**: The default `SIMILARITY_THRESHOLD = 0.35` is an initial experimental baseline and should be tuned using an evaluation dataset.
- **First-Run Model Download**: The first execution downloads `all-MiniLM-L6-v2` (~90 MB) into `.cache/models` before running offline.

## Troubleshooting

- **PowerShell `Activate.ps1` blocked (`PSSecurityException`)**: Run commands directly via `.\.venv\Scripts\python.exe ...` or use Command Prompt with `.venv\Scripts\activate.bat`.
- **Slow first run**: Downloading `all-MiniLM-L6-v2` happens once; subsequent runs reuse `.cache/models`.
- **Supabase connection error**: Verify `.env` values (`SUPABASE_DB_HOST`, `SUPABASE_DB_PASSWORD`, `SUPABASE_DB_SSLMODE=require`) and run `scripts/test_supabase_connection.py`.
