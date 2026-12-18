# Configuration & Secret Management Audit (Stage 9.6)

This document details environment configuration, secret separation, startup validation, and `.gitignore` protections for **Mini Knowledge AI – RAG Assistant**.

## 1. Secret & Privilege Separation

- **Frontend / User-Facing Path (`app.py`, `src/services/auth_service.py`, `src/repositories/supabase_rest.py`):**
  - Uses only `SUPABASE_URL` and `SUPABASE_ANON_KEY` + the authenticated user's Supabase JWT.
  - `load_supabase_auth_config()` explicitly rejects any `SUPABASE_ANON_KEY` that matches `SUPABASE_SERVICE_ROLE` or carries a JWT `role: "service_role"` claim (`ConfigurationError`).
- **Server-Side PostgreSQL Path (`src/database.py`, `scripts/promote_admin.py`, `migrations/`):**
  - Uses `SUPABASE_DB_HOST`, `SUPABASE_DB_PORT`, `SUPABASE_DB_NAME`, `SUPABASE_DB_USER`, `SUPABASE_DB_PASSWORD`, and mandatory `SUPABASE_DB_SSLMODE=require` (`require`, `verify-ca`, or `verify-full`).
  - `SupabaseConfig.__str__` and `AuthSession.__str__` mask secret fields (`password='***'`, `access_token='***'`, `refresh_token='***'`).
- **Codebase Audit:** `Select-String` confirmed zero application code or user scripts reference `SUPABASE_SERVICE_ROLE` (only `src/services/prompt_guard.py` lists the identifier string in `_LEAKAGE_MARKERS` to block leakage).

## 2. Startup Validation (`validate_startup_config`)

- `validate_startup_config()` in `src/config.py` verifies:
  - Valid `https://` `SUPABASE_URL` and non-`service_role` `SUPABASE_ANON_KEY`.
  - Valid `ResourceLimitsConfig` (`MAX_UPLOAD_SIZE_MB <= 50`, `MAX_PDF_PAGES <= 200`, `MAX_EXTRACTED_TEXT_CHARS <= 500000`, `MAX_CHUNKS_PER_DOCUMENT <= 2000`, `CHUNK_BATCH_SIZE <= 500`).
  - Valid `RETRIEVAL_TOP_K` (`1..10`) and `RETRIEVAL_SIMILARITY_THRESHOLD` (`0.0..1.0`).
  - Valid `http://`/`https://` `OLLAMA_BASE_URL` and `OLLAMA_MODEL`.
- Missing or insecure settings raise `ConfigurationError` with actionable variable names instead of falling back silently.

## 3. Environment & `.gitignore` Hygiene

- `.gitignore` excludes `.env`, `.env.local`, `*.env`, `.streamlit/secrets.toml`, `.venv/`, and `.cache/`.
- `.env.example` contains placeholders only (no real keys, passwords, or JWTs).
- Automated tests pass `load_env=False` or `patch.dict(os.environ, ..., clear=True)` so unit tests remain isolated from production `.env` credentials.
