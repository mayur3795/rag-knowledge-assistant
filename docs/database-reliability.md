# Database Performance & Reliability Report (Stage 9.4)

This document records the live Supabase PostgreSQL + `pgvector` audit, optimizations implemented in Stage 9.4, query-plan evidence, and recovery guarantees for **Mini Knowledge AI – RAG Assistant**.

## 1. Audited Schema, Indexes & Security Posture

- **Tables (all with `rowsecurity = true`):**
  - `public.user_profiles` (`id` PK/FK → `auth.users` `ON DELETE CASCADE`, `idx_user_profiles_email`, `user_profiles_role_check`)
  - `public.documents` (`id` PK, `user_id` FK → `auth.users` `ON DELETE CASCADE`, `idx_documents_user_id`, `idx_documents_user_status_created`, `documents_status_check`, `documents_file_type_check`, `documents_file_size_positive_check`)
  - `public.document_chunks` (`id` PK, `document_id` FK → `public.documents` `ON DELETE CASCADE`, `UNIQUE (document_id, chunk_index)`, `idx_document_chunks_document_id`, `idx_document_chunks_embedding` `USING hnsw (embedding vector_cosine_ops)`, `document_chunks_chunk_index_nonneg_check`, `document_chunks_content_nonempty_check`)
- **RPC Permissions (`pg_proc`):**
  - User-facing RPCs (`ingest_document_with_chunks`, `begin_document_ingestion`, `append_document_chunks_batch`, `complete_document_ingestion`, `match_document_chunks`, `list_user_documents`, `cleanup_stale_processing_documents`) are all `SECURITY INVOKER` with `SET search_path = public, pg_temp` and `EXECUTE` granted solely to `authenticated` (revoked from `PUBLIC` and `anon`).
  - Admin RPCs (`admin_list_users`, `admin_set_user_active`) are `SECURITY DEFINER` gated by `public.current_user_is_admin()` with `SET search_path = public, pg_temp` and expose zero document contents.

## 2. Stage 9.4 Improvements Implemented (`migrations/004_db_reliability.sql`)

1. **Composite Index (`idx_documents_user_status_created`):** Added `(user_id, status, created_at DESC)` on `public.documents` to speed up user-scoped document listing, RLS-filtered semantic joins, and stale-upload cleanup.
2. **Offset Pagination (`list_user_documents(p_limit, p_offset)`):** Added non-negative `p_offset` validation (`22023`) and `OFFSET v_offset` pagination while preserving backward compatibility for callers omitting `p_offset`. Exposed `offset` in `DocumentRepository.list_documents`.
3. **Bounded Per-RPC `statement_timeout`:** Enforced `SET LOCAL statement_timeout = '10000'` inside `match_document_chunks`, `list_user_documents`, and `cleanup_stale_processing_documents` so runaway queries fail safely without touching Supavisor connection startup parameters.
4. **Interrupted Batched-Ingestion Recovery (`cleanup_stale_processing_documents`):**
   - Batched uploads (`Stage 9.3`) insert documents in `'processing'` state, which are strictly excluded from `match_document_chunks` (`WHERE d.status = 'completed'`).
   - If a client crashes mid-upload without triggering `DocumentRepository`'s immediate `DELETE` rollback, `public.cleanup_stale_processing_documents(p_max_age_minutes DEFAULT 15)` (`SECURITY INVOKER`, RLS-bound to `d.user_id = auth.uid()`) safely removes only the caller's own stale `'processing'` records (`ON DELETE CASCADE` removes partial chunks) without affecting fresh uploads, completed documents, or other tenants.
- **Rollback Script:** [004_db_reliability_rollback.sql](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/migrations/004_db_reliability_rollback.sql)

## 3. Live PostgreSQL Query-Plan & Benchmark Evidence

Executed inside a rolled-back transaction against live Supabase PostgreSQL (`30` synthetic documents / `60` synthetic 384-d chunks split evenly across two synthetic tenants):

- **HNSW Retrieval Plan (`SET LOCAL hnsw.iterative_scan = strict_order`, `enable_seqscan = off`):**
  - `Index Scan using idx_document_chunks_embedding on document_chunks dc` (`actual time=1.645..1.685 ms, rows=3`)
  - `SubPlan 2 -> Index Scan using idx_documents_user_status_created on documents d_1` (`actual time=0.167..0.408 ms, rows=15`)
  - Total Server Plan/Exec: `Planning Time: 0.977 ms`, `Execution Time: 2.304 ms`
- **Paginated Document Listing Plan (`LIMIT 10 OFFSET 5`):**
  - `Planning Time: 0.625 ms`, `Execution Time: 1.918 ms`
- **Remote SSL End-to-End RPC Latency (`N=10` calls over internet to Supabase):**
  - `match_document_chunks(3, 0.35)`: `median = 298.84 ms`, `p95 = 311.53 ms`, `max = 594.20 ms` (first warm-up)
  - `list_user_documents(10, 5)`: `median = 298.36 ms`, `p95 = 299.59 ms`, `max = 593.95 ms`
- **Interrupted Upload Recovery Verification:**
  - `cleanup_stale_processing_documents(15)` deleted User A's `30 min`-old `'processing'` record (`CLEANUP_DELETED_A = 1`), preserved User A's fresh `'processing'` record (`fresh_a.pdf`), and left User B's `30 min`-old `'processing'` record (`stale_b.pdf`) untouched.
