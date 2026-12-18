# Deployment Readiness Guide (Stage 9.9)

This guide covers local and private-server setup, environment configuration, ordered database migrations, health verification, backup/recovery, and security limitations without deploying publicly or activating paid services.

## 1. Local & Private Startup Sequence

1. **Create/Activate Python 3.12+ virtual environment & install dependencies:**
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. **Start local Ollama and pull the free CPU model (`~986 MB`):**
   ```powershell
   ollama serve
   ollama pull qwen2.5:1.5b
   ```
3. **Configure `.env` (copy from [`.env.example`](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/.env.example)):**
   - Fill `SUPABASE_DB_HOST`, `SUPABASE_DB_PORT`, `SUPABASE_DB_NAME`, `SUPABASE_DB_USER`, `SUPABASE_DB_PASSWORD`, `SUPABASE_DB_SSLMODE=require`.
   - Fill `SUPABASE_URL` and `SUPABASE_ANON_KEY` (strictly the publishable/anon key — never `service_role`).
   - Optionally tune `MAX_UPLOAD_SIZE_MB` (`<= 50`), `MAX_PDF_PAGES` (`<= 200`), `MAX_EXTRACTED_TEXT_CHARS` (`<= 500000`), `MAX_CHUNKS_PER_DOCUMENT` (`<= 2000`), `CHUNK_BATCH_SIZE` (`100`), `OLLAMA_MODEL`, and `OLLAMA_TIMEOUT_SECONDS`.
4. **Apply SQL migrations in exact order (idempotent, non-destructive):**
   1. [migrations/001_auth_ownership_rls.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/001_auth_ownership_rls.sql)
   2. [migrations/002_security_hardening.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/002_security_hardening.sql)
   3. [migrations/003_batched_ingestion.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/003_batched_ingestion.sql)
   4. [migrations/004_db_reliability.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/004_db_reliability.sql)
5. **Provision the first admin user server-side:**
   - First register normally through Supabase Auth (Sign Up + email verification).
   - Then promote via server-side CLI (`psycopg` using `.env`):
     ```powershell
     .\.venv\Scripts\python.exe scripts/promote_admin.py --email user@domain.com --role admin
     ```
6. **Start Streamlit application:**
   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run app.py --server.headless true
   ```

## 2. Health Verification Commands

- **Startup configuration validation (zero secrets printed):**
  ```powershell
  .\.venv\Scripts\python.exe -c "from src.config import validate_startup_config; print(validate_startup_config())"
  ```
- **Supabase PostgreSQL connectivity & schema check:**
  ```powershell
  .\.venv\Scripts\python.exe scripts/test_supabase_connection.py
  ```
- **Streamlit HTTP health endpoint:** `GET http://localhost:8501/_stcore/health` → `200 ok`
- **Full runtime health summary (in UI sidebar):** Click **Check Full System Health** (`streamlit`, `embeddings`, `supabase_auth`, `ollama`).

## 3. Docker Assessment (Decision: Deferred / Not Required Now)

- On Windows 16 GB RAM CPU-only machines, running Docker Desktop + WSL2 VM alongside PyTorch (`~523 MB` RSS) and Ollama (`~1 GB` model) adds significant memory overhead and complicates host Ollama GPU/CPU sharing.
- Keeping `.venv` + native Ollama is simpler, faster, and consumes fewer resources. Containerizing Streamlit (`Dockerfile`) should only be added when deploying to a dedicated Linux host/VPS.

## 4. Backup, Recovery & Operational Troubleshooting

- **Database Backups:** Use Supabase Dashboard backups or `pg_dump` via SSL prior to schema changes. Reverse-order rollback SQL scripts (`004` → `003` → `002` → `001` `*_rollback.sql`) exist in `migrations/`.
- **Interrupted Uploads:** Orphaned `'processing'` documents from crashed uploads are ignored by semantic search (`WHERE status = 'completed'`) and can be cleaned up safely per user via `DocumentRepository.cleanup_stale_processing_documents(session)` (`cleanup_stale_processing_documents` RPC).
- **Ollama Unavailable:** App startup, document upload, and retrieval continue working; chat reports an actionable `ollama serve` / `ollama pull qwen2.5:1.5b` recovery message.
- **Security Limitations:**
  - Direct `psycopg` connections (`postgres` role) have `rolbypassrls = true` and must never be exposed to frontend/user paths.
  - Free-tier Supabase pauses after prolonged inactivity and enforces built-in auth rate limits; Streamlit itself does not implement an application-layer IP rate limiter.
  - Scanned/image-only PDFs are unsupported (OCR is intentionally excluded).
