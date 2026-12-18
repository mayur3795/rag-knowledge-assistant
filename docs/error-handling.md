# Application Error Handling & Resilience Guide (Stage 9.2)

This document details the centralized exception taxonomy, HTTP/SQLSTATE error mapping, timeout and retry policy, and failure-recovery workflows implemented in Stage 9.2 for **Mini Knowledge AI – RAG Assistant**.

## 1. Centralized Error Taxonomy (`src/exceptions.py`)

All application exceptions inherit from `AppError`, preserving standard Python bases (`ValueError`, `RuntimeError`, `PermissionError`) for backward compatibility while carrying non-sensitive diagnostic fields (`operation`, `correlation_id`, `http_status`, `pg_code`, `retryable`).

| Category Base | Domain Subclasses | Typical Cause |
| --- | --- | --- |
| `AuthenticationBaseError` | `AuthenticationError`, `SessionExpiredError` | Invalid credentials, missing/expired JWT, invalid refresh token, malformed Auth JSON |
| `AuthorizationBaseError` | `AuthorizationError`, `AccountDisabledError` | Non-admin invoking admin RPC, RLS denial (`42501`), disabled user (`is_active=false`) |
| `ValidationError` | `DocumentValidationError`, `ChunkingError`, `RetrievalValidationError`, `CitationValidationError` | Empty query, invalid `top_k`/threshold/UUID, invalid upload parameters, fabricated citations |
| `DocumentError` | `DocumentTooLargeError` (`FileTooLargeError`), `DocumentProcessingError` (`CorruptedPDFError`, `PasswordProtectedPDFError`, `NoExtractableTextError`, `InvalidTextEncodingError`, `DocumentResourceLimitError`) | >10 MB upload, >200 PDF pages, >500k extracted chars, encrypted/corrupt/scanned PDF, invalid UTF-8 |
| `EmbeddingBaseError` | `EmbeddingError`, `EmbeddingModelLoadError`, `EmptyEmbeddingInputError`, `InvalidEmbeddingError` | Missing/corrupted local model cache, empty input, non-finite or wrong-dimension vectors |
| `DatabaseError` | `DatabaseConnectionError`, `DatabaseTimeoutError`, `DatabaseConstraintError`, `DuplicateRecordError`, `RecordNotFoundError`, `DocumentPersistenceError`, `RetrievalPersistenceError` | Supabase network/5xx failure, query timeout (`57014`/504), SQL constraint (`22023`/`23505`), missing row (`PGRST116`) |
| `LLMError` | `LLMUnavailableError` (`OllamaUnavailableError`), `OllamaTimeoutError`, `OllamaModelNotFoundError`, `OllamaGenerationError` | Ollama offline, model not pulled, CPU generation timeout, OOM, malformed/empty JSON response |
| `ConfigurationBaseError` | `ConfigurationError`, `OllamaConfigError` | Missing or invalid `.env` configuration |

## 2. Supabase / PostgREST & Database Error Mapping

Handled in `src/repositories/supabase_rest.py` and `src/database.py`:

| HTTP Status / SQLSTATE | Mapped Exception | Retryable? | User-Facing Behavior |
| --- | --- | --- | --- |
| HTTP `401` | `SessionExpiredError` | No | Prompts user to sign in again and clears active session |
| HTTP `403` / `42501` | `AuthorizationError` | No | Access denied; never bypasses RLS or falls back to `service_role` |
| HTTP `409` / `23505` | `DuplicateRecordError` | No | Safe duplicate notification |
| `22023` / `23514` / `22P02` | `DatabaseConstraintError` | No | Safe invalid-input message (no raw SQL or constraint names) |
| HTTP `408`, `504` / `57014` | `DatabaseTimeoutError` | Only on `GET`/read RPCs | Suggests retrying shortly |
| HTTP `404` / `PGRST116` | `RecordNotFoundError` | No | Clean not-found handling |
| HTTP `500`, `502`, `503` | `DatabaseConnectionError` | Only `502`/`503` on reads | Safe temporary unavailability notice |
| Malformed non-JSON body | `DatabaseError` | No | Never leaks raw `JSONDecodeError` or upstream body |

## 3. Timeouts & Bounded Retry Policy

| Component | Env Variable | Default Timeout | Retry Policy |
| --- | --- | --- | --- |
| Supabase Auth & PostgREST | `SUPABASE_AUTH_TIMEOUT_SECONDS` | `15.0s` | Max `2` attempts (`0.25s` backoff) **only** on idempotent `GET` requests & read RPCs (`match_document_chunks`, `list_user_documents`) for `Timeout`, `ConnectionError`, or HTTP `408/429/502/503/504`. Never retries mutations (`sign_in`, `sign_up`, `ingest_document_with_chunks`, `DELETE`). |
| PostgreSQL TCP Connect | `SUPABASE_DB_CONNECT_TIMEOUT` | `10s` (`1..60s`) | Single connect attempt; `reusable_db_connection` drops broken connections and surfaces `DatabaseConnectionError`/`DatabaseTimeoutError`. |
| Ollama Health Probe (`/api/tags`) | `min(5.0, OLLAMA_TIMEOUT_SECONDS)` | `5.0s` | Max `2` attempts (`0.25s` backoff) on transient `Timeout`/`ConnectionError`/`502`/`503`/`504`. |
| Ollama Generation (`/api/chat`) | `OLLAMA_TIMEOUT_SECONDS` | `60.0s` | `1` attempt only (no blind duplicate LLM generations). Distills OOM, missing model (`404`), timeout, and empty/malformed responses cleanly. |

## 4. Safe Logging & Streamlit UI Recovery

- Logs include `correlation_id` (`cid`), `operation`, HTTP status, SQLSTATE, and exception class name — never passwords, JWTs, refresh tokens, `anon`/`service_role` keys, or private document text.
- `format_safe_user_error()` renders safe `AppError` messages and suppresses unexpected raw internal exception details.
- In `app.py`, any `AuthenticationError`, `SessionExpiredError`, or `AccountDisabledError` during upload, chat, or admin actions immediately clears `auth_session`, `cached_documents`, `chat_messages`, and `auth_session_validated_at` via `_reset_user_session_data(clear_auth=True)` and returns the user to Sign In.

## 5. Verification Coverage

- Automated unit & UI tests (`tests/test_error_handling.py` + existing suites): **`112/112` passed** (`17.117s`).
- Live PostgreSQL RLS (`scripts/verify_rls_db.py`): **`9/9` passed** (`19s`).
- Live two-user Auth + PostgREST + Ollama RAG E2E (`scripts/verify_e2e_phase8_auth.py`): **PASS** (`1m16s`).
