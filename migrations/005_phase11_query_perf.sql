-- Phase 11 Database Query Performance & Index Optimization Migration
-- Non-destructive & backward-compatible (with full rollback script):
-- 1. Drops redundant idx_documents_user_id (covered by idx_documents_user_status_created)
-- 2. Adds partial composite index idx_documents_user_dedup for targeted duplicate lookup
-- 3. Rewrites list_user_documents to paginate documents BEFORE counting chunks
-- 4. Splits match_document_chunks into unfiltered vs document-filtered branches with late row lookup

BEGIN;

-- 1. Drop redundant leading-column prefix index (covered by idx_documents_user_status_created)
DROP INDEX IF EXISTS public.idx_documents_user_id;

-- 2. Partial composite B-tree index accelerating targeted duplicate lookup (file_name, file_size, status='completed')
CREATE INDEX IF NOT EXISTS idx_documents_user_dedup
    ON public.documents (user_id, file_name, file_size, created_at DESC)
    WHERE status = 'completed';

-- 3. Paginate documents FIRST, then count chunks only for the selected page (<= 100 rows)
CREATE OR REPLACE FUNCTION public.list_user_documents(
    p_limit integer DEFAULT 50,
    p_offset integer DEFAULT 0
)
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
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_uid uuid := auth.uid();
    v_limit integer := LEAST(GREATEST(COALESCE(p_limit, 50), 1), 100);
    v_offset integer := COALESCE(p_offset, 0);
BEGIN
    IF v_uid IS NULL OR NOT public.current_user_is_active() THEN
        RAISE EXCEPTION 'Unauthorized: active authenticated user required.'
            USING ERRCODE = '42501';
    END IF;

    IF v_offset < 0 THEN
        RAISE EXCEPTION 'Invalid p_offset: must be zero or positive.'
            USING ERRCODE = '22023';
    END IF;

    SET LOCAL statement_timeout = '10000';

    RETURN QUERY
    WITH paged_docs AS (
        SELECT
            d.id,
            d.user_id,
            d.file_name,
            d.file_type,
            d.file_size,
            d.status,
            d.created_at
        FROM public.documents d
        WHERE d.user_id = v_uid
        ORDER BY d.created_at DESC, d.id DESC
        LIMIT v_limit
        OFFSET v_offset
    ),
    chunk_counts AS (
        SELECT
            c.document_id,
            COUNT(*)::integer AS chunk_count
        FROM public.document_chunks c
        WHERE c.document_id IN (SELECT pd.id FROM paged_docs pd)
        GROUP BY c.document_id
    )
    SELECT
        pd.id,
        pd.user_id,
        pd.file_name,
        pd.file_type,
        pd.file_size,
        pd.status,
        pd.created_at,
        COALESCE(cc.chunk_count, 0)::integer AS chunk_count
    FROM paged_docs pd
    LEFT JOIN chunk_counts cc ON cc.document_id = pd.id
    ORDER BY pd.created_at DESC, pd.id DESC;
END;
$$;

REVOKE ALL ON FUNCTION public.list_user_documents(integer, integer) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.list_user_documents(integer, integer) TO authenticated;

-- 4. Split match_document_chunks cleanly (no OR predicate) with late row lookup for content/metadata
CREATE OR REPLACE FUNCTION public.match_document_chunks(
    query_embedding vector(384),
    match_count integer DEFAULT 3,
    similarity_threshold double precision DEFAULT 0.35,
    filter_document_id uuid DEFAULT NULL
)
RETURNS TABLE (
    document_id uuid,
    file_name text,
    chunk_index integer,
    content text,
    page_number integer,
    metadata jsonb,
    cosine_distance double precision
)
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_uid uuid := auth.uid();
    v_candidate_limit integer;
BEGIN
    IF v_uid IS NULL OR NOT public.current_user_is_active() THEN
        RAISE EXCEPTION 'Unauthorized: active authenticated user required.'
            USING ERRCODE = '42501';
    END IF;

    IF match_count IS NULL OR match_count < 1 OR match_count > 10 THEN
        RAISE EXCEPTION 'Invalid match_count: must be between 1 and 10.'
            USING ERRCODE = '22023';
    END IF;

    IF similarity_threshold IS NULL OR similarity_threshold < 0.0 OR similarity_threshold > 1.0 THEN
        RAISE EXCEPTION 'Invalid similarity_threshold: must be between 0.0 and 1.0.'
            USING ERRCODE = '22023';
    END IF;

    SET LOCAL statement_timeout = '10000';
    -- Preserve pgvector 0.8+ HNSW iterative scanning across RLS-filtered tenant rows.
    SET LOCAL hnsw.iterative_scan = strict_order;
    v_candidate_limit := LEAST(GREATEST(match_count * 3, match_count), 30);

    IF filter_document_id IS NULL THEN
        RETURN QUERY
        WITH user_candidates AS (
            SELECT
                dc.id AS chunk_id,
                dc.document_id,
                (dc.embedding <=> query_embedding)::double precision AS cosine_distance
            FROM public.document_chunks dc
            ORDER BY dc.embedding <=> query_embedding ASC
            LIMIT v_candidate_limit
        )
        SELECT
            d.id AS document_id,
            d.file_name,
            dc.chunk_index,
            dc.content,
            dc.page_number,
            dc.metadata,
            uc.cosine_distance
        FROM user_candidates uc
        JOIN public.document_chunks dc ON dc.id = uc.chunk_id
        JOIN public.documents d ON d.id = uc.document_id
        WHERE d.status = 'completed'
          AND d.user_id = v_uid
          AND (1.0 - uc.cosine_distance) >= similarity_threshold
        ORDER BY uc.cosine_distance ASC
        LIMIT match_count;
    ELSE
        RETURN QUERY
        WITH user_candidates AS (
            SELECT
                dc.id AS chunk_id,
                dc.document_id,
                (dc.embedding <=> query_embedding)::double precision AS cosine_distance
            FROM public.document_chunks dc
            WHERE dc.document_id = filter_document_id
            ORDER BY dc.embedding <=> query_embedding ASC
            LIMIT v_candidate_limit
        )
        SELECT
            d.id AS document_id,
            d.file_name,
            dc.chunk_index,
            dc.content,
            dc.page_number,
            dc.metadata,
            uc.cosine_distance
        FROM user_candidates uc
        JOIN public.document_chunks dc ON dc.id = uc.chunk_id
        JOIN public.documents d ON d.id = uc.document_id
        WHERE d.status = 'completed'
          AND d.user_id = v_uid
          AND (1.0 - uc.cosine_distance) >= similarity_threshold
        ORDER BY uc.cosine_distance ASC
        LIMIT match_count;
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION public.match_document_chunks(vector, integer, double precision, uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.match_document_chunks(vector, integer, double precision, uuid) TO authenticated;

COMMIT;
