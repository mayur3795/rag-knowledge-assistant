# Architecture — Mini Knowledge AI – RAG Assistant

This document describes the Phase 5 document ingestion, Phase 6 semantic search & retrieval, Phase 7 local Ollama RAG, and Phase 8 multi-user Supabase Auth + RLS architecture.

## 1. Document Ingestion Architecture

```text
User Upload (PDF / TXT) via Streamlit UI (app.py)
        │
        ▼
[1] File Validation & Extraction  (src/services/document_extractor.py)
    - Sanitize filename (strip paths / control chars)
    - Check extension (.pdf / .txt), max size (10 MB default), content signatures
    - Safe isolated temp file handling for PyMuPDF
    - Extract page-by-page text (PDF) or UTF-8/BOM text (TXT)
        │
        ▼
[2] Text Preprocessing            (src/services/text_processor.py)
    - Normalize line endings (\r\n / \r -> \n)
    - Strip NUL & control chars, collapse redundant spaces
    - Preserve paragraph boundaries, code, URLs, symbols, and math
        │
        ▼
[3] Token-Aware Chunking          (src/services/chunking_service.py)
    - ~800 tokens per chunk, ~120 tokens overlap
    - Model-compatible tokenizer (all-MiniLM-L6-v2) with deterministic fallback
    - Deterministic chunk_index (0..N-1), word-boundary safe
    - Preserves per-page and cross-page metadata
        │
        ▼
[4] Local Embedding Generation    (src/services/embedding_service.py)
    - sentence-transformers/all-MiniLM-L6-v2 (CPU inference)
    - Lazy model loading + module-level cache + local cache dir (.cache/models)
    - Normalized 384-d vectors, dimension & finiteness validation
        │
        ▼
[5] Transactional Persistence     (src/repositories/document_repository.py)
    - Server-side psycopg 3 + pgvector adapter over SSL (sslmode=require)
    - Atomic transaction: insert document ('processing') -> insert chunks -> update ('completed')
    - Automatic rollback on any DB failure
        │
        ▼
IngestionResult -> Rendered in Streamlit UI
```

## 2. Module Responsibilities

| Module | Responsibility |
| --- | --- |
| `src/config.py` | Loads `.env` via `python-dotenv`, validates required Supabase PostgreSQL settings (`ConfigurationError`), and redacts secrets in string representations. |
| `src/database.py` | Opens and closes SSL-enforced `psycopg` connections (`get_db_connection`, `db_connection`, `close_connection`) and wraps connection errors in `DatabaseConnectionError` without leaking credentials. |
| `src/models/document.py` | Typed dataclasses: `ExtractedPage`, `ExtractedDocument`, `DocumentChunk`, `DocumentRecord`, `IngestionResult`. |
| `src/services/document_extractor.py` | Filename sanitization, extension/size/signature checks, safe temp handling, and PyMuPDF / UTF-8 text extraction. |
| `src/services/text_processor.py` | Non-destructive whitespace normalization and page filtering. |
| `src/services/chunking_service.py` | Token-bounded overlapping chunking with paragraph/sentence/word splitting and cross-page tracking. |
| `src/services/embedding_service.py` | Lazy-loaded, cached local CPU embedding generation with 384-d and finite-value validation. |
| `src/repositories/document_repository.py` | Parameterized, transaction-safe CRUD operations on `public.documents` and `public.document_chunks` using `pgvector`. |
| `src/services/ingestion_service.py` | Orchestrates all stages end-to-end, checks duplicate `(file_name, file_size)` uploads, tracks timing, and maps exceptions to safe `IngestionResult` objects. |
| `app.py` | Streamlit upload UI, file preview, rerun-safe processing button, summary metrics, and Supabase document list rendered via backend modules. |

## 3. Database Interaction Flow

1. `DocumentRepository` obtains a server-side SSL connection from `db_connection()` and registers the `pgvector` adapter via `pgvector.psycopg.register_vector(conn)`.
2. Before embedding/persistence, `IngestionService` checks `find_completed_document(file_name, file_size)` when `allow_duplicate=False`.
3. `save_document_with_chunks()` executes inside `with conn.transaction():`:
   - `INSERT INTO public.documents (file_name, file_type, file_size, status)` with `'processing'` returning `id`.
   - `executemany` into `public.document_chunks (document_id, chunk_index, content, page_number, embedding, metadata)` using `Jsonb(metadata)` and 384-dimensional vectors.
   - `UPDATE public.documents SET status = 'completed' WHERE id = %s`.
4. If any insert or update fails, `psycopg` rolls back the entire transaction so no partial chunks or stuck `'processing'` document rows remain.

## 4. Embedding Generation Flow

- **Model**: `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions, CPU-only, zero external API calls).
- **Caching**: Downloaded once into `MODEL_CACHE_DIR` (default `.cache/models`) and cached in memory in `_MODEL_CACHE` keyed by `(model_name, cache_dir, device)`.
- **Normalization & Validation**: `normalize_embeddings=True` produces unit-length vectors suitable for cosine similarity (`<=>` / HNSW index). Every batch is checked for count, dimension (`384`), and finite floating-point numbers.

## 5. Error Handling

- Domain-specific exceptions (`DocumentValidationError` subclasses, `ChunkingError`, `EmbeddingError` subclasses, `ConfigurationError`, `DatabaseConnectionError`, `DocumentPersistenceError`) isolate failures per stage.
- `IngestionService.ingest_document` catches expected failures and unexpected internal errors, returning `IngestionResult(status="failed", error_message=...)` without exposing raw stack traces or secrets to the UI.

## 6. Security Considerations

- **Server-Side Secrets Only**: PostgreSQL credentials live exclusively in `.env` (ignored by `.gitignore`), loaded only by `src/config.py`, and never exposed to client/UI state.
- **Privileged DB Connection & RLS**: Connecting directly to PostgreSQL with a privileged database role (such as `postgres`) can bypass PostgreSQL Row Level Security (RLS). RLS alone does not protect data accessed through a privileged connection; credentials must remain strictly server-side and RLS must not be weakened.
- **Upload Safety**: Uploaded bytes are never executed, filenames are stripped of path traversal segments before display, PyMuPDF reads from an isolated temporary directory using a fixed internal name (`upload.pdf`), and SQL uses strictly parameterized queries.
- **Local Privacy (Free-First)**: Document text and search queries are processed and embedded entirely on local CPU—no document contents or queries are sent to external embedding or LLM APIs.

## 7. Semantic Search & Retrieval Architecture (Phase 6)

```text
User Question
      │
      ▼
[1] Input Validation              (src/models/retrieval.py, src/services/retrieval_service.py)
    - Non-empty query string, Top-K in [1, 10] (default 3), threshold in [0.0, 1.0] (default 0.35)
      │
      ▼
[2] Query Embedding Generation    (src/services/embedding_service.py :: embed_query)
    - Reuses cached sentence-transformers/all-MiniLM-L6-v2 on local CPU (384-d, normalized)
      │
      ▼
[3] HNSW Vector Similarity Search (src/repositories/retrieval_repository.py)
    - CTE scans `public.document_chunks` using `dc.embedding <=> %s ASC LIMIT candidate_limit`
      so PostgreSQL can use `idx_document_chunks_embedding` (`vector_cosine_ops`)
    - Joins `public.documents` (`status = 'completed'`), filters `1 - cosine_distance >= threshold`
      │
      ▼
[4] Source Metadata & Response    (RetrievalResponse / RetrievedChunk)
    - Preserves `document_id`, `file_name`, `chunk_index`, `page_number`, `page_numbers`, `similarity`
    - Returns empty results (`has_results=False`) when no chunks meet `similarity_threshold`
```

### Similarity Threshold Design & Limitations

- `SIMILARITY_THRESHOLD = 0.35` (`RETRIEVAL_SIMILARITY_THRESHOLD`) is an **initial experimental baseline** for `all-MiniLM-L6-v2` cosine similarity (`1 - cosine_distance`), not a universal relevance cutoff.
- Cosine scores vary by domain, query length, and chunk length; weak matches below the threshold are discarded rather than forced into results.
- `RetrievalConfig` makes both `TOP_K` and `SIMILARITY_THRESHOLD` configurable so empirical threshold tuning can be run against an evaluation dataset in future phases.

## 8. Grounded RAG & Local LLM Architecture (Phase 7)

See [docs/llm-integration.md](llm-integration.md) and [docs/performance-optimization.md](performance-optimization.md) for full details and benchmark measurements.

- **Modules**:
  - `src/models/rag.py`: `OllamaHealthStatus`, `SourceCitation`, `RagResponse`.
  - `src/services/llm_service.py`: `OllamaConfig`, `OllamaService` (`/api/tags` health check, `/api/chat` CPU inference, timeout/model error handling).
  - `src/services/prompt_guard.py`: `inspect_user_query`, `sanitize_untrusted_chunk`, `contains_system_leakage`.
  - `src/services/rag_service.py`: `RagConfig`, `RagService` (orchestrates validation, retrieval, short-circuit on empty context, XML-delimited context isolation, Ollama generation, and citation validation).
- **UI**: `app.py` shares one `@st.cache_resource` `EmbeddingService` across ingestion and retrieval, caches the document list per `user_id` in `st.session_state`, and provides **Ask Questions**, **Upload & Manage Documents**, and admin-only **Admin Panel** tabs. Verified end-to-end with Ollama `0.40.23` (`qwen2.5:1.5b`).

## 9. Multi-User Authentication & RLS Architecture (Phase 8)

See [docs/authentication-security.md](authentication-security.md) for complete migration, policy, and security details.

- **Auth & Sessions (`src/services/auth_service.py`)**: Uses Supabase Auth REST endpoints with `SUPABASE_URL` + `SUPABASE_ANON_KEY`. Passwords and JWT signing are delegated to Supabase Auth.
- **Database Enforcement (`src/repositories/supabase_rest.py`)**: Ordinary user-facing operations execute over Supabase PostgREST using the user's own Bearer JWT (`authenticated` role, `rolbypassrls = false`), hitting RLS-protected tables and `SECURITY INVOKER` RPCs (`ingest_document_with_chunks`, `match_document_chunks`, `list_user_documents`).
- **Role Protection**: `public.user_profiles` defaults every signup to `role='user'` via `handle_new_user()`, blocks self-promotion via column grants + `protect_user_profile_columns()`, and gates admin actions behind `public.current_user_is_admin()`.
