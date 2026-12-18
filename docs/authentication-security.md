# Phase 8 — Authentication, Authorization & Multi-User Security

This document describes the Phase 8 security architecture, Supabase Auth integration, PostgreSQL RLS ownership enforcement, role management, migrations, and rollback procedures.

## 1. Authentication Architecture

- **Provider**: Supabase Auth (Free tier, zero paid auth providers, zero custom password storage or custom JWT signing).
- **Flows Implemented** (`src/services/auth_service.py`):
  - Sign up (`POST /auth/v1/signup`) with email validation and minimum password length (`>= 6`). Supports both immediate-session and email-verification-required Supabase project settings.
  - Sign in (`POST /auth/v1/token?grant_type=password`).
  - Automatic session refresh (`POST /auth/v1/token?grant_type=refresh_token`) when the JWT is near or past expiry.
  - Remote session validation (`GET /auth/v1/user`) + server-authoritative profile check.
  - Sign out (`POST /auth/v1/logout`) plus full session-state cleanup.
  - Password reset (`POST /auth/v1/recover`).

## 2. Authorization Architecture

- **Database-Enforced Execution Path**: All ordinary user operations (`user_profiles`, `documents`, `document_chunks`, `ingest_document_with_chunks`, `match_document_chunks`, `list_user_documents`) execute over Supabase PostgREST (`src/repositories/supabase_rest.py`) authenticated with the caller's Bearer JWT (`Authorization: Bearer <access_token>` and `apikey: SUPABASE_ANON_KEY`).
- **Why Not Direct `postgres` Connections for Users**: Direct `psycopg` connections using `postgres` have `rolbypassrls = true` and bypass RLS. Therefore, `psycopg` is reserved strictly for migrations, health checks, and server-side admin provisioning CLI (`scripts/promote_admin.py`).
- **Service-Layer Enforcement**: `IngestionService`, `RetrievalService`, `RagService`, `DocumentRepository`, and `RetrievalRepository` independently reject `None`, invalid, expired, or disabled `AuthSession` objects before executing operations.

## 3. User Roles & Privilege Escalation Prevention

- **Table**: `public.user_profiles` (`id`, `email`, `full_name`, `role` in `('user', 'admin')`, `is_active`, `created_at`, `updated_at`).
- **Default Role**: Signup trigger `public.handle_new_user()` on `auth.users` unconditionally sets `role = 'user'` and `is_active = true`, ignoring any `role` field in `raw_user_meta_data`.
- **Immutable Protected Columns**:
  - Column-level grant allows `authenticated` to update ONLY `full_name` (`GRANT UPDATE (full_name)`).
  - `BEFORE UPDATE` trigger `public.protect_user_profile_columns()` raises `42501` if `authenticated` or `anon` attempts to change `id`, `email`, `role`, or `is_active`.
- **Admin Boundaries**:
  - Admins access `admin_list_users()` and `admin_set_user_active(target_user_id, active)` (`SECURITY DEFINER`, `SET search_path = public, pg_temp`, verifying `public.current_user_is_admin()`).
  - Admins cannot disable themselves and **do not** gain access to other users' private documents or chunks.

## 4. Session Lifecycle & Streamlit Isolation

- Each user's `AuthSession` (with `access_token` and `refresh_token` marked `repr=False`) lives strictly in per-browser `st.session_state["auth_session"]`.
- Global `@st.cache_resource` caches only stateless infrastructure (`EmbeddingService`, `AuthService`, `IngestionService`, `RagService`). No user tokens or user records are ever stored in global mutable state.
- `_ensure_session_isolation()` and `cached_documents_owner_id` wipe `chat_messages`, `cached_documents`, `last_upload_signature`, and `last_ingestion_result` immediately on sign-out or user switch.

## 5. Database Ownership Model & Legacy Data

- `public.documents.user_id` (`uuid REFERENCES auth.users(id) ON DELETE CASCADE`, `DEFAULT auth.uid()`) links each document to its owner.
- `user_id` is nullable at the schema level so any legacy unassigned rows (`user_id IS NULL`) remain **inaccessible to all normal users and admins** under RLS (`user_id IS NOT NULL AND user_id = auth.uid()`).
- **Reconciling Legacy Unassigned Rows (if any)**: Inspect via server-side SQL (`SELECT id, file_name, created_at FROM public.documents WHERE user_id IS NULL;`) and explicitly assign ownership (`UPDATE public.documents SET user_id = '<target-auth-user-uuid>' WHERE id = '<doc-id>';`) after confirming the legitimate owner.

## 6. RLS Policies Summary

- **`public.user_profiles`**:
  - `SELECT`: `id = auth.uid()`
  - `UPDATE`: `id = auth.uid() AND public.current_user_is_active()` (with column-level `full_name` restriction + trigger).
- **`public.documents`**:
  - `SELECT`, `INSERT`, `UPDATE`, `DELETE`: `user_id IS NOT NULL AND user_id = auth.uid() AND public.current_user_is_active()`.
  - `BEFORE UPDATE` trigger prevents changing `user_id`.
- **`public.document_chunks`**:
  - `SELECT`, `INSERT`, `UPDATE`, `DELETE`: `public.current_user_is_active() AND EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_chunks.document_id AND d.user_id IS NOT NULL AND d.user_id = auth.uid())`.
- **`anon` role**: `REVOKE ALL` on `user_profiles`, `documents`, `document_chunks`, and all Phase 8 RPCs.

## 7. Secure pgvector Retrieval

- `public.match_document_chunks(query_embedding vector(384), match_count int, similarity_threshold float, filter_document_id uuid)` is `SECURITY INVOKER` with `SET search_path = public, pg_temp` and `SET LOCAL hnsw.iterative_scan = strict_order;` (for full `pgvector 0.8.2` HNSW recall under RLS pre-filtering).
- Runs strictly as the calling `authenticated` user (`d.user_id = auth.uid()`), enforcing document ownership inside PostgreSQL.

## 8. First-Admin Provisioning

1. Register the user normally via the Streamlit **Sign Up** tab (created with `role = 'user'`).
2. Run the trusted server-side CLI on the host:
   ```powershell
   .\.venv\Scripts\python.exe scripts/promote_admin.py --email admin@example.com --role admin
   ```

## 9. Environment Variables & Sensitivity

| Variable | Sensitivity | Purpose |
| --- | --- | --- |
| `SUPABASE_URL` | Public project URL | Supabase Auth & PostgREST endpoint (`https://<ref>.supabase.co`) |
| `SUPABASE_ANON_KEY` | Public client key (RLS-bound) | Required `apikey` header for Supabase Auth & PostgREST |
| `SUPABASE_AUTH_TIMEOUT_SECONDS` | Non-secret | HTTP timeout (default `15s`) |
| `SUPABASE_DB_*` | **Strict Server-Side Secret** | Direct PostgreSQL connection for migrations/admin CLI only; never expose to frontend |

## 10. Migration & Rollback Instructions

- **Apply**: Execute [migrations/001_auth_ownership_rls.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/001_auth_ownership_rls.sql) via Supabase SQL Editor or `psycopg`.
- **Rollback**: Execute [migrations/001_auth_ownership_rls_rollback.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/001_auth_ownership_rls_rollback.sql) to drop auth ownership functions, policies, triggers, `user_id`, and `public.user_profiles`.

## 11. Test Instructions

```powershell
# Offline unit, security, and UI tests (98 tests)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Live PostgreSQL RLS & role-escalation verification (rolled-back transaction)
.\.venv\Scripts\python.exe scripts/verify_rls_db.py

# Live Supabase Auth + PostgREST E2E (requires SUPABASE_ANON_KEY in .env)
.\.venv\Scripts\python.exe scripts/verify_e2e_phase8_auth.py
```

## 12. Live Verification Status & Security Limitations

- **Verified (PASS):**
  - **Automated Regression Suite**: `98/98` tests passed (`unittest discover -s tests -v`), covering Auth lifecycle, role escalation prevention, cross-user isolation, prompt-injection defense, citation validation, ingestion, retrieval, and Streamlit UI isolation.
  - **Live PostgreSQL RLS (`scripts/verify_rls_db.py`)**: `9/9` checks passed inside a rolled-back transaction (signup role trigger enforcement, User A RPC ingest/retrieve, self-promotion & admin RPC rejection `42501`, User B cross-user isolation, `anon` rejection `42501`, admin user disable without document access, and disabled-user retrieval rejection `42501`).
  - **Live Two-User Supabase Auth + PostgREST + Ollama RAG E2E (`scripts/verify_e2e_phase8_auth.py`)**: Executed end-to-end (`exit code 0`, `1m51s`) with two confirmed synthetic accounts and `mailer_autoconfirm=False` preserved:
    - Auth negative checks: rejected invalid credentials, invalid refresh token, and tampered JWT.
    - PostgREST `anon` rejection: `401`/`403` on `documents`, `document_chunks`, `rpc/admin_list_users`, and `rpc/list_user_documents`.
    - Live User A & User B `sign_in`, session validation, token refresh, and `sign_out`.
    - Authenticated PDF (User A) and TXT (User B) ingestion, per-user listing, and cross-user isolation (User A/B `get`, `list`, `document_chunks` HTTP query returning `[]`, and `delete` returning `False`).
    - Normal users blocked (`AuthorizationError`) from `admin_list_users`.
    - Live PostgREST authenticated retrieval median: **`971.0 ms`**.
    - Live Ollama (`qwen2.5:1.5b`) grounded RAG with user-specific citations (`User A: total=11658.8ms, llm=9595.5ms`, `User B with chunk injection neutralized: total=3798.9ms, llm=1656.9ms`) and zero citations / insufficient-context on cross-user queries.
    - Live disabled-user rejection (`is_active=false`) verified and restored.
    - Synthetic test documents cleaned up (`0` rows remaining in `public.documents` and `public.document_chunks`).
  - **Streamlit & Ollama Health**: Streamlit `/_stcore/health` returned `200 ok`; `OllamaService().check_health()` confirmed `available=True` and `qwen2.5:1.5b` installed.
- **Security Guarantee**: `SUPABASE_SERVICE_ROLE` is never read or used anywhere in `app.py`, `src/`, or `scripts/verify_e2e_phase8_auth.py`.
- No rate-limiting proxy is added in front of Streamlit itself; Supabase Auth enforces built-in rate limits on the free tier.
