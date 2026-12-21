# Database Design — Supabase PostgreSQL & `pgvector`

This document describes the live relational and vector database schema enforced across migrations `001`–`005` in `migrations/`.

## E. Supabase Database Entity-Relationship Diagram

```mermaid
erDiagram
    AUTH_USERS {
        uuid id PK
        text email
        jsonb raw_user_meta_data
    }
    USER_PROFILES {
        uuid id PK, FK
        text email
        text full_name
        text role "CHECK ('user','admin')"
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }
    DOCUMENTS {
        uuid id PK
        uuid user_id FK "DEFAULT auth.uid()"
        text file_name
        text file_type "CHECK ('pdf','txt')"
        bigint file_size "CHECK (> 0)"
        text status "CHECK ('uploaded','processing','completed','failed')"
        timestamptz created_at
    }
    DOCUMENT_CHUNKS {
        uuid id PK
        uuid document_id FK "ON DELETE CASCADE"
        integer chunk_index "CHECK (>= 0)"
        text content "CHECK (nonempty)"
        integer page_number
        vector_384 embedding "HNSW vector_cosine_ops"
        jsonb metadata
    }

    AUTH_USERS ||--|| USER_PROFILES : "handle_new_user() trigger"
    AUTH_USERS ||--o{ DOCUMENTS : "user_id ON DELETE CASCADE"
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : "document_id ON DELETE CASCADE"
```

## Schema, Indexes & Constraints

1. **`public.user_profiles`**
   - Primary & foreign key `id -> auth.users(id) ON DELETE CASCADE`.
   - `role` constrained to `('user', 'admin')`, defaulting to `'user'` via `handle_new_user()`.
   - `idx_user_profiles_email` B-tree index on `(email)`.
   - Column-level grant limits `authenticated` updates strictly to `(full_name)`, reinforced by `protect_user_profile_columns()` trigger.
2. **`public.documents`**
   - `user_id` (`uuid REFERENCES auth.users(id) ON DELETE CASCADE`, `DEFAULT auth.uid()`), protected from ownership change by `prevent_document_owner_change()`.
   - Constraints: `documents_status_check`, `documents_file_type_check` (`'pdf'`, `'txt'`), `documents_file_size_positive_check` (`> 0`).
   - Indexes: `documents_pkey`, composite `idx_documents_user_status_created (user_id, status, created_at DESC)`, and partial composite `idx_documents_user_dedup (user_id, file_name, file_size, created_at DESC) WHERE status = 'completed'` (redundant `idx_documents_user_id` dropped in Migration `005`).
3. **`public.document_chunks`**
   - `document_id -> public.documents(id) ON DELETE CASCADE`.
   - `embedding vector(384)` indexed via `idx_document_chunks_embedding USING hnsw (embedding vector_cosine_ops)`.
   - Constraints: `UNIQUE (document_id, chunk_index)`, `document_chunks_chunk_index_nonneg_check`, `document_chunks_content_nonempty_check`.
   - Indexes: `document_chunks_pkey`, `document_chunks_document_id_chunk_index_key`, `idx_document_chunks_document_id`, `idx_document_chunks_embedding`.

## RPC Inventory

| Function | Volatility / Security | Purpose |
| --- | --- | --- |
| `ingest_document_with_chunks` | `SECURITY INVOKER` | Atomic single-batch document + chunk insert (`<= 2000` chunks, input validated) |
| `begin_document_ingestion` | `SECURITY INVOKER` | Starts `'processing'` document for batched uploads (`> 100` chunks) |
| `append_document_chunks_batch` | `SECURITY INVOKER` | Appends `1..500` validated chunks (`<= 2000` total) with `FOR UPDATE` ownership check |
| `complete_document_ingestion` | `SECURITY INVOKER` | Promotes `'processing'` document to `'completed'` after verifying `>= 1` chunk |
| `match_document_chunks` | `SECURITY INVOKER` | Split unfiltered vs `filter_document_id` HNSW cosine search with late row lookup (`hnsw.iterative_scan = strict_order`, `statement_timeout = '10000'`) |
| `list_user_documents` | `SECURITY INVOKER` | Pre-limit paginated (`p_limit`, `p_offset`) document listing CTE (`created_at DESC, id DESC`) counting chunks only for the selected page |
| `cleanup_stale_processing_documents` | `SECURITY INVOKER` | Cleans caller-owned `'processing'` documents older than `p_max_age_minutes` |
| `admin_list_users`, `admin_set_user_active` | `SECURITY DEFINER` | Admin-only user directory & activation toggle (`current_user_is_admin()`, zero document access) |

## Migrations & Rollbacks

- Forward migrations: `migrations/001_auth_ownership_rls.sql` → `002_security_hardening.sql` → `003_batched_ingestion.sql` → `004_db_reliability.sql` → `005_phase11_query_perf.sql`.
- Rollback scripts: `migrations/005_phase11_query_perf_rollback.sql` → `004` → `003` → `002` → `001`.
