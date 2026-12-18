# Dependency & Code Quality Audit Report (Stage 9.7)

This document records the dependency inventory, compatibility checks, static code quality scan, and circular-import verification for **Mini Knowledge AI – RAG Assistant**.

## 1. Direct Dependencies (`requirements.txt`)

| Package | Constraint | Installed (`.venv`) | Purpose |
| --- | --- | --- | --- |
| `streamlit` | `>=1.40.0` | `1.68.0` | Web UI framework |
| `python-dotenv` | `>=1.0.1` | `1.2.4` | `.env` loading |
| `requests` | `>=2.31.0` | `2.34.2` | Supabase Auth/PostgREST & local Ollama HTTP client |
| `psycopg[binary]` | `>=3.2.0` | `3.3.10` | Server-side SSL PostgreSQL driver (migrations, health checks) |
| `pgvector` | `>=0.3.6` | `0.5.1` | PostgreSQL vector adapter |
| `PyMuPDF` | `>=1.24.0` | `2.2` | In-memory PDF text extraction |
| `sentence-transformers` | `>=3.0.0` | `6.3.0` | Local CPU 384-d `all-MiniLM-L6-v2` embeddings |
| `numpy` | `>=1.26.0` | `2.5.5` | Vectorized embedding validation |

- **Excluded Frameworks (Zero-bloat & Free Policy):** No LangChain, LlamaIndex, ChromaDB, Pinecone, Redis, or paid API SDKs installed.
- **Dependency Consistency (`pip check`):** `No broken requirements found.`

## 2. Static & Code Quality Findings

1. **Unused Imports Removed:** Removed leftover `os` and `DEFAULT_MAX_FILE_SIZE_BYTES` in `app.py`, `time` in `src/observability.py`, and `DEFAULT_MAX_FILE_SIZE_BYTES` in `src/services/ingestion_service.py`.
2. **Explicit Direct Dependencies:** Added `requests>=2.31.0` and `numpy>=1.26.0` explicitly to `requirements.txt` because both are directly imported in `src/` (previously only implied as transitive dependencies).
3. **Bytecode & Exception Hygiene:** `compileall` exited `0` across `app.py`, `src/`, `scripts/`, and `tests/`; AST audit confirmed `0` bare `except:` clauses across all source and script files (`6,281` total LOC across `26` application modules).
4. **Circular Import Check:** Verified all `21` modules in `src/` import cleanly with zero circular dependency errors (`ALL_IMPORTS_OK: 21`), including reverse-order isolated imports.
5. **Known Limitation:** Offline `pip-audit` vulnerability scanning is not pre-installed in `.venv` and depends on external advisory feeds; package bounds in `requirements.txt` track modern Python 3.12 releases cleanly.
