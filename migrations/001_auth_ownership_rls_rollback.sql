-- Rollback for Auth Ownership & RLS Migration (001_auth_ownership_rls.sql)
-- Note: Dropping user_id or user_profiles will remove ownership and role metadata.

BEGIN;

DROP FUNCTION IF EXISTS public.admin_set_user_active(uuid, boolean);
DROP FUNCTION IF EXISTS public.admin_list_users();
DROP FUNCTION IF EXISTS public.list_user_documents(integer);
DROP FUNCTION IF EXISTS public.match_document_chunks(vector, integer, double precision, uuid);
DROP FUNCTION IF EXISTS public.ingest_document_with_chunks(text, text, bigint, jsonb);

DROP POLICY IF EXISTS document_chunks_delete_own ON public.document_chunks;
DROP POLICY IF EXISTS document_chunks_update_own ON public.document_chunks;
DROP POLICY IF EXISTS document_chunks_insert_own ON public.document_chunks;
DROP POLICY IF EXISTS document_chunks_select_own ON public.document_chunks;

DROP POLICY IF EXISTS documents_delete_own ON public.documents;
DROP POLICY IF EXISTS documents_update_own ON public.documents;
DROP POLICY IF EXISTS documents_insert_own ON public.documents;
DROP POLICY IF EXISTS documents_select_own ON public.documents;

DROP TRIGGER IF EXISTS trg_prevent_document_owner_change ON public.documents;
DROP FUNCTION IF EXISTS public.prevent_document_owner_change();
DROP INDEX IF EXISTS idx_documents_user_id;
ALTER TABLE public.documents DROP COLUMN IF EXISTS user_id;

DROP POLICY IF EXISTS user_profiles_update_own ON public.user_profiles;
DROP POLICY IF EXISTS user_profiles_select_own ON public.user_profiles;
DROP TRIGGER IF EXISTS trg_protect_user_profile_columns ON public.user_profiles;
DROP FUNCTION IF EXISTS public.protect_user_profile_columns();
DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;
DROP FUNCTION IF EXISTS public.handle_new_user();
DROP FUNCTION IF EXISTS public.current_user_is_admin();
DROP FUNCTION IF EXISTS public.current_user_is_active();
DROP TABLE IF EXISTS public.user_profiles;

COMMIT;
