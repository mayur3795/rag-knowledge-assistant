-- Rollback for Stage 9.4 Database Performance & Reliability Migration (004)

BEGIN;

DROP FUNCTION IF EXISTS public.cleanup_stale_processing_documents(integer);
DROP INDEX IF EXISTS public.idx_documents_user_status_created;

DROP FUNCTION IF EXISTS public.list_user_documents(integer, integer);
CREATE OR REPLACE FUNCTION public.list_user_documents(p_limit integer DEFAULT 50)
RETURNS TABLE (
    id uuid,
    user_id uuid,
    file_name text,
    file_type text,
    file_size bigint,
    status text,
    created_at timestamptz,
    chunk_count integer
)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
    SELECT
        d.id,
        d.user_id,
        d.file_name,
        d.file_type,
        d.file_size,
        d.status,
        d.created_at,
        COUNT(c.id)::integer AS chunk_count
    FROM public.documents d
    LEFT JOIN public.document_chunks c ON c.document_id = d.id
    WHERE d.user_id = auth.uid()
      AND public.current_user_is_active()
    GROUP BY d.id
    ORDER BY d.created_at DESC
    LIMIT LEAST(GREATEST(COALESCE(p_limit, 50), 1), 100);
$$;

REVOKE ALL ON FUNCTION public.list_user_documents(integer) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.list_user_documents(integer) TO authenticated;

COMMIT;
