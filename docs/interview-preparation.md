# Technical Interview Preparation — Mini Knowledge AI – RAG Assistant

Concise architectural talking points, design trade-offs, and debugging stories grounded in the actual codebase.

## 1. 60-Second Elevator Pitch

> "I built **Mini Knowledge AI**, a local-first, multi-user RAG assistant in Python and Streamlit backed by Supabase PostgreSQL (`pgvector`), local CPU `all-MiniLM-L6-v2` embeddings, and local Ollama (`qwen2.5:1.5b`) inference. Unlike typical toy RAG demos that use a shared global vector store or privileged DB keys, every upload, listing, deletion, and HNSW vector search runs over Supabase PostgREST under the caller's own JWT, enforced by PostgreSQL Row Level Security (`auth.uid()`) with `hnsw.iterative_scan = strict_order`."

## 2. Key Architectural Decisions & Trade-Offs

- **Why PostgREST + User JWT instead of direct `psycopg` for user requests?**
  - Direct `postgres` connections have `rolbypassrls = true`, which bypasses PostgreSQL RLS. Executing user queries through `SupabaseRestClient` (`Authorization: Bearer <user_jwt>`) guarantees PostgreSQL enforces `auth.uid()` ownership on every row and `SECURITY INVOKER` RPC. Direct `psycopg` is restricted strictly to server-side health checks, migrations, and `scripts/promote_admin.py`.
- **Why local `all-MiniLM-L6-v2` + `qwen2.5:1.5b` instead of hosted APIs?**
  - Satisfies a strict `₹0` / zero-paid-API budget and keeps document text completely private on the host machine, while fitting comfortably within a 16 GB RAM CPU-only Windows laptop (~490 MB Python RSS + ~1 GB Ollama model).
- **Why HNSW `iterative_scan = strict_order` inside `match_document_chunks`?**
  - Standard HNSW top-K scans can under-return results when PostgreSQL RLS filters out rows owned by other tenants. Enabling `SET LOCAL hnsw.iterative_scan = strict_order` (`pgvector 0.8.2`) ensures HNSW continues scanning until the authenticated user's Top-K matches are satisfied.
- **Why both single-RPC and batched ingestion (`migrations/003` & `004`)?**
  - Documents up to `100` chunks use one atomic `ingest_document_with_chunks` RPC; larger documents (up to `2,000` chunks) stream in `100`-chunk batches (`begin_document_ingestion` → `append_document_chunks_batch` → `complete_document_ingestion`) while staying in `'processing'` status (invisible to retrieval) and cleaning up via RLS `DELETE` or `cleanup_stale_processing_documents` if interrupted.

## 3. Real Bugs Discovered & Fixed During Development

1. **BERT 512-Token Tensor Crash (`Stage 9.8`):** `chunking_service.py` originally mutated `model_max_length = 1_000_000` on the shared `SentenceTransformer` tokenizer, causing PyTorch `BertEmbeddings` to crash on 512–800 token chunks (`tensor a (692) must match tensor b (512)`). Fixed by leaving `model_max_length` untouched and only suppressing the tokenizer length-warning logger during token counting.
2. **Stale Disabled-User UI State (`Stage 9.1`):** `app.py` originally skipped remote validation on reruns (`verify_remote=False`). Added `60s` TTL remote revalidation (`SESSION_REMOTE_VERIFY_TTL_SECONDS`) and immediate state wipe on `AccountDisabledError`.
3. **Shared `requests.Session` Cookie Jar (`Stage 9.1`):** `@st.cache_resource` singletons shared `requests.Session` cookie jars across Streamlit sessions; fixed via `configure_stateless_http_session()` (`DefaultCookiePolicy(allowed_domains=[])`).
4. **Fabricated Citation Fallback (`Stage 9.1`) & Post-Delete Re-upload (`Stage 10.2`):** Fixed `_validate_answer_and_citations()` to reject answers containing only fabricated `[S#]`/filenames, and fixed `app.py` deletion to clear `last_upload_signature` and display a persistent deletion notice across `st.rerun()`.

## 4. Likely Follow-Up Questions

- **How would you scale this to 1,000 concurrent users?** Replace Streamlit's single-process runtime with a FastAPI backend, `asyncpg`/`psycopg_pool` (or pure PostgREST/Supabase Edge), externalize Ollama to a GPU inference server (vLLM/Ollama), and add Redis/gateway rate limiting.
- **What are the known limitations?** No OCR for scanned image-only PDFs, duplicate detection uses `(file_name, file_size)` rather than SHA-256 in DB, `0.35` similarity threshold is an experimental baseline, and CPU LLM generation takes ~2.5–19s depending on prompt size.
