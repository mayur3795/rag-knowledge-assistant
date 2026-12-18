# Security Audit Report — Stage 9.1

This document records the Stage 9.1 application security audit, findings, implemented remediations, SQL hardening migration, and verification results for **Mini Knowledge AI – RAG Assistant**.

## 1. Audit Scope

- **Authentication & Session Lifecycle**: `src/services/auth_service.py`, `src/models/auth.py`, `src/repositories/supabase_rest.py`, `app.py`
- **Authorization, RLS & Database Functions**: `migrations/001_auth_ownership_rls.sql`, live PostgreSQL `pg_tables`, `pg_policies`, `pg_constraint`, `pg_proc`, `information_schema` privileges, `src/database.py`, `scripts/promote_admin.py`
- **File Upload & Extraction**: `src/services/document_extractor.py`, `src/services/ingestion_service.py`, `src/repositories/document_repository.py`
- **Prompt Injection & Citation Safety**: `src/services/prompt_guard.py`, `src/services/rag_service.py`, `src/services/retrieval_service.py`, `src/repositories/retrieval_repository.py`

## 2. Verified Strong Controls (Baseline)

- **Critical / High findings:** `0`
- Password storage, hashing, and JWT signing are delegated to Supabase Auth; `AuthSession` redacts `access_token` and `refresh_token` in `__repr__` and `__str__`.
- `SUPABASE_SERVICE_ROLE` is never read or referenced in `app.py`, `src/`, or `scripts/verify_e2e_phase8_auth.py`.
- All user tables (`public.documents`, `public.document_chunks`, `public.user_profiles`) enforce Row Level Security (`rowsecurity = true`) scoped to `{authenticated}` via `auth.uid()` and `public.current_user_is_active()`.
- `anon` has zero table grants and zero RPC `EXECUTE` grants on application functions.

## 3. Findings & Remediations Implemented

| ID | Severity | Finding | Remediation Implemented | Status |
| --- | --- | --- | --- | --- |
| `9.1-M1` | Medium | `app.py` called `validate_session(..., verify_remote=False)` on every rerun, allowing a newly disabled user's cached Streamlit UI state to persist until JWT expiry. | Added TTL-bounded remote revalidation (`SESSION_REMOTE_VERIFY_TTL_SECONDS = 60.0`, `auth_session_validated_at`) in `app.py` and immediate wipe of `auth_session`, `cached_documents`, and `chat_messages` on `AccountDisabledError`. | Resolved |
| `9.1-M2` | Medium | `public.ingest_document_with_chunks` RPC lacked server-side bounds on `p_file_name`, `p_file_type`, `p_file_size`, `p_chunks` length, `chunk_index`, and `page_number`. | Added backward-compatible `CHECK` constraints (`documents_file_type_check`, `documents_file_size_positive_check`, `document_chunks_chunk_index_nonneg_check`, `document_chunks_content_nonempty_check`) and strict validation inside `public.ingest_document_with_chunks` via `migrations/002_security_hardening.sql`. | Resolved |
| `9.1-M3` | Medium | Prompt-injection regexes only scanned single lines, `_LEAKAGE_MARKERS` omitted key env/tag names, and `chunk.file_name` was interpolated unescaped into XML context attributes. | Added multi-line span-mapped injection detection (`sanitize_untrusted_chunk`, `inspect_user_query`) and expanded `_LEAKAGE_MARKERS` in `src/services/prompt_guard.py`; added `html.escape(..., quote=True)` in `src/services/rag_service.py`; stripped `<>"'` and capped filenames (`<= 255`) in `src/services/document_extractor.py`. | Resolved |
| `9.1-M4` | Medium | `_extract_pdf_pages` wrote untrusted PDF bytes to a temp directory on disk despite opening from memory, and neither PDF page count nor extracted text length was capped. | Removed disk `TemporaryDirectory` write in `src/services/document_extractor.py` (strictly in-memory PyMuPDF stream parsing) and enforced configurable `MAX_PDF_PAGES` (default `200`) and `MAX_EXTRACTED_TEXT_CHARS` (default `500,000`) via `DocumentResourceLimitError`. | Resolved |
| `9.1-L1` | Low | Trigger functions (`handle_new_user`, `protect_user_profile_columns`, `prevent_document_owner_change`) carried default `PUBLIC`/`anon`/`authenticated` `EXECUTE` ACLs in `pg_proc`. | Revoked `EXECUTE` from `PUBLIC`, `anon`, and `authenticated` in `migrations/002_security_hardening.sql` (verified triggers still execute normally during `verify_rls_db.py`). | Resolved |
| `9.1-L2` | Low | `@st.cache_resource` singletons (`AuthService`, `SupabaseRestClient`) shared `requests.Session` cookie jars across Streamlit sessions. | Added `configure_stateless_http_session()` in `src/config.py` using `DefaultCookiePolicy(allowed_domains=[])` so `Set-Cookie` headers are never stored or sent. | Resolved |
| `9.1-L3` | Low | `app.py` exposed raw unexpected `Exception` strings in `st.error`/`st.warning`; `AuthService` lacked max email/password length caps, upstream JWT/URL filtering, and pre-RPC UUID validation in `admin_set_user_active`. | Genericized unexpected UI exceptions in `app.py`, enforced `email <= 254` and `6 <= password <= 128`, redacted URL/JWT fragments in `_extract_error_message`, validated `uuid.UUID(target_user_id)` in `AuthService.admin_set_user_active`, and removed dead `admin_users_cache` key. | Resolved |
| `9.1-L4` | Low | `_validate_answer_and_citations` attached all retrieved chunks as fallback citations even when the LLM returned only fabricated citations (`[S99]`, `invented.txt`). | Rejected fabricated-only answers (`invalid_citations` non-empty and `cited_ids_in_order` empty) by returning `INSUFFICIENT_CONTEXT_ANSWER` with `citations=[]` and `has_sufficient_context=False`. | Resolved |

## 4. Incremental Migration & Rollback

- **Applied:** `migrations/002_security_hardening.sql` (verified live constraints and `pg_proc` ACLs).
- **Rollback:** `migrations/002_security_hardening_rollback.sql`.

## 5. Verification Summary

- **Automated Unit & Security Suite:** `104/104` passed (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`, `21.843s`).
- **PostgreSQL RPC Invalid-Input Rejection:** `bad_type`, `bad_size`, `neg_idx`, and `empty_txt` all rejected by `public.ingest_document_with_chunks` with SQLSTATE `22023` (rolled back cleanly).
- **Live PostgreSQL RLS Verification:** `9/9` passed (`.\.venv\Scripts\python.exe scripts/verify_rls_db.py`, `18s`).
- **Live Two-User HTTP E2E + Ollama RAG Verification:** Passed (`.\.venv\Scripts\python.exe scripts/verify_e2e_phase8_auth.py`, `exit code 0`, `1m38s`).
- **Health Checks:** Streamlit `/_stcore/health` `200 ok`; Ollama `qwen2.5:1.5b` available at `http://localhost:11434`.

## 6. Remaining Security & Production Risks (Addressed in Later Phase 9 Stages)

- **Centralized Error Handling & Logging Schema (Stages 9.2 & 9.5):** Auth/UI/pipeline error taxonomy and structured JSON/correlation logging remain to be standardized in Stages 9.2 and 9.5.
- **Ingestion/Chunking Memory & Pagination Caps (Stages 9.3 & 9.4):** Deeper chunk-count, batch-embedding memory, and document listing pagination hardening are scoped to Stages 9.3 and 9.4.
- **No Server-Side Streamlit Login Rate Limiter:** Application-level brute-force rate limiting relies on Supabase Auth free-tier rate limits.
