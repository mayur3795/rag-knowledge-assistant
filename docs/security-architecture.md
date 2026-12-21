# Security Architecture — Mini Knowledge AI – RAG Assistant

This document summarizes the defense-in-depth security architecture across authentication, PostgreSQL Row Level Security (RLS), file validation, prompt-injection defense, and secret isolation.

## D. Authentication and Authorization Flow

```mermaid
sequenceDiagram
    participant U as User Browser
    participant App as Streamlit UI (app.py)
    participant Auth as AuthService
    participant SAuth as Supabase Auth (/auth/v1)
    participant DB as Supabase PostgREST + RLS

    U->>App: Enter email & password (Sign In / Sign Up)
    App->>Auth: sign_in() / sign_up()
    Auth->>SAuth: POST /token or /signup (apikey=ANON_KEY)
    SAuth-->>Auth: access_token (JWT) + refresh_token + user
    Auth->>DB: GET /rest/v1/user_profiles (Bearer JWT)
    DB-->>Auth: Profile (role='user'|'admin', is_active)
    alt is_active == false
        Auth->>SAuth: best-effort logout
        Auth-->>App: AccountDisabledError -> block & clear state
    else is_active == true
        Auth-->>App: AuthSession (tokens repr=False)
        App->>App: Store per-user state in st.session_state
    end

    Note over App,DB: Every 60s TTL (or expired token), validate_session(verify_remote=True) re-checks /auth/v1/user + user_profiles
```

## F. Multi-User RLS Security Flow

```mermaid
flowchart LR
    UA["User A (Bearer JWT A)"] --> PG["PostgREST (role=authenticated)"]
    UB["User B (Bearer JWT B)"] --> PG
    ANON["Anonymous Caller (No User JWT)"] -->|401 / 403 / 42501| DENIED["Blocked at DB & PostgREST"]

    PG --> RLS["PostgreSQL RLS Policies"]
    RLS -->|"auth.uid() == user_id AND current_user_is_active()"| DocsA["User A Documents & Chunks Only"]
    RLS -->|"auth.uid() == user_id AND current_user_is_active()"| DocsB["User B Documents & Chunks Only"]

    ADM["Admin (role='admin')"] -->|admin_list_users / admin_set_user_active| Profiles["public.user_profiles (No Document Access)"]
```

## Key Security Guarantees

1. **Privilege Separation:** User-facing runtime (`app.py`, `AuthService`, `SupabaseRestClient`) uses only `SUPABASE_URL` + `SUPABASE_ANON_KEY` + user JWTs; `load_supabase_auth_config()` explicitly rejects any `service_role` key supplied as `SUPABASE_ANON_KEY`.
2. **Self-Promotion Prevention:** `handle_new_user()` forces `role='user'` on signup regardless of metadata; `authenticated` only holds `UPDATE (full_name)`; `protect_user_profile_columns()` trigger raises `42501` on any attempt to modify `id`, `email`, `role`, or `is_active`.
3. **Stateless HTTP Clients:** `configure_stateless_http_session()` disables cookie jars on shared `requests.Session` instances so cookies cannot leak across users.
4. **Upload & Extraction Safety:** Rejects non-`.pdf`/`.txt` extensions, blocks executable/archive magic bytes (`MZ`, `ELF`, `PK\x03\x04`, `Rar!`, gzip, `7z`), parses PDFs strictly in-memory without temp-disk writes, strips markup characters from filenames, and caps pages (`200`), extracted chars (`500,000`), and chunks (`2,000`).
5. **Prompt Injection & Leakage Guards:** `inspect_user_query()` blocks override directives and delimiter spoofing; `sanitize_untrusted_chunk()` neutralizes single-line and multi-line split injections; `contains_system_leakage()` blocks leaked internal markers; `_validate_answer_and_citations()` rejects fabricated citations.
6. **Secret Redaction:** `SensitiveDataFilter` scrubs JWTs, Bearer tokens, and secret key-value pairs from logs; `SupabaseConfig.__str__` and `AuthSession.__str__` mask sensitive fields.

For detailed audit findings and SQL verification, see [docs/security-audit.md](security-audit.md), [docs/authentication-security.md](authentication-security.md), and [docs/phase-11-performance-report.md](phase-11-performance-report.md) (Phase 11 TTL token-fingerprint binding, non-cached retrieval security rationale, and live RLS verification).
