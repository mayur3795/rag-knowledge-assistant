# Structured Logging, Observability & Health Checks (Stage 9.5)

This document details the lightweight, zero-cost observability architecture implemented in `src/observability.py`.

## 1. Privacy-Safe Structured Logging

- **Formatter (`StructuredLogFormatter`):** `UTC_ISO8601 | LEVEL | logger_name | message`
- **Redaction & Anti-Forging Filter (`SensitiveDataFilter` & `sanitize_log_value`):**
  - Strips `\r`, `\n`, and ASCII control characters from user-controlled values (e.g., filenames) to prevent log forging.
  - Redacts Bearer tokens, JWTs (`eyJ...`), and sensitive key-value patterns (`password=`, `apikey=`, `anon_key=`, `service_role=`, `access_token=`, `refresh_token=`, `authorization=`) before records hit stdout/stderr.
  - Document text, raw queries, and `.env` values are never logged.
- **Idempotent Initialization:** `configure_logging()` attaches one handler cleanly at `app.py` startup so Streamlit reruns never duplicate log lines.

### Example Sanitized Log Lines
```text
2026-12-18T05:20:01Z | INFO    | src.services.ingestion_service | Ingested document [cid=a1b2c3d4 op=ingest_document user_id=28729561-... doc_id=9de7c41e-... pages=1 chunks=1 extract_ms=14.2 chunk_ms=3.1 embed_ms=22.4 db_ms=412.0 total_ms=455.3].
2026-12-18T05:20:10Z | INFO    | src.services.retrieval_service | Retrieval completed [cid=e5f60718 op=retrieve user_id=28729561-... results=1 top_k=3 threshold=0.35 duration_ms=971.0].
2026-12-18T05:20:14Z | INFO    | src.services.rag_service | RAG completed [cid=e5f60718 op=rag_answer user_id=28729561-... status=success retrieval_count=1 citations=1 retrieval_ms=971.0 llm_ms=2150.4 total_ms=3128.0].
2026-12-18T05:21:00Z | WARNING | src.services.auth_service | Sign-in failed [cid=18c9198b op=sign_in http=400].
```

## 2. Operational Metrics (`METRICS = OperationalMetrics()`)

Thread-safe in-process counters and rolling timing windows (`maxlen=200`):
- **Counters:** `uploads_total`, `uploads_failed`, `uploads_duplicate`, `retrievals_total`, `rag_requests_total`, `no_context_total`, `errors_total`, `timeouts_total`, `auth_failures_total`, `authz_failures_total`.
- **Stage Timings (ms):** `extraction`, `chunking`, `embedding`, `persistence`, `upload_total`, `retrieval`, `llm_generation`, `rag_total`.

## 3. System Health Aggregation (`collect_system_health`)

Accessible in the Streamlit sidebar (**Check Full System Health**) or programmatically:
- `streamlit`: runtime availability & version.
- `embeddings`: checks whether `all-MiniLM-L6-v2` is loaded in memory or cached in `.cache/models`.
- `supabase_auth`: probes `GET /auth/v1/settings` using `SUPABASE_ANON_KEY` (non-privileged).
- `supabase_db` (CLI/server diagnostic): optional `SELECT 1` PostgreSQL check.
- `ollama`: verifies `http://localhost:11434/api/tags` and `qwen2.5:1.5b` availability.
