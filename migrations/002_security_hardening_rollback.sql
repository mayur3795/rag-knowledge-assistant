-- Rollback for Stage 9.1 Security Hardening Migration (002)

BEGIN;

ALTER TABLE public.document_chunks DROP CONSTRAINT IF EXISTS document_chunks_content_nonempty_check;
ALTER TABLE public.document_chunks DROP CONSTRAINT IF EXISTS document_chunks_chunk_index_nonneg_check;
ALTER TABLE public.documents DROP CONSTRAINT IF EXISTS documents_file_size_positive_check;
ALTER TABLE public.documents DROP CONSTRAINT IF EXISTS documents_file_type_check;

-- Restore Phase 8 ingest_document_with_chunks function definition
CREATE OR REPLACE FUNCTION public.ingest_document_with_chunks(
    p_file_name text,
    p_file_type text,
    p_file_size bigint,
    p_chunks jsonb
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
    v_doc_id uuid;
    v_created_at timestamptz;
    v_chunk_count integer;
BEGIN
    IF v_uid IS NULL OR NOT public.current_user_is_active() THEN
        RAISE EXCEPTION 'Unauthorized: active authenticated user required.'
            USING ERRCODE = '42501';
    END IF;

    IF p_chunks IS NULL OR jsonb_typeof(p_chunks) <> 'array' OR jsonb_array_length(p_chunks) = 0 THEN
        RAISE EXCEPTION 'Invalid payload: at least one chunk is required.'
            USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.documents (user_id, file_name, file_type, file_size, status)
    VALUES (v_uid, p_file_name, p_file_type, p_file_size, 'processing')
    RETURNING documents.id, documents.created_at
    INTO v_doc_id, v_created_at;

    INSERT INTO public.document_chunks (
        document_id,
        chunk_index,
        content,
        page_number,
        embedding,
        metadata
    )
    SELECT
        v_doc_id,
        (elem->>'chunk_index')::integer,
        elem->>'content',
        NULLIF(elem->>'page_number', '')::integer,
        (elem->>'embedding')::vector(384),
        COALESCE(elem->'metadata', '{}'::jsonb)
    FROM jsonb_array_elements(p_chunks) AS elem;

    GET DIAGNOSTICS v_chunk_count = ROW_COUNT;

    UPDATE public.documents
    SET status = 'completed'
    WHERE documents.id = v_doc_id
      AND documents.user_id = v_uid;

    RETURN QUERY
    SELECT
        v_doc_id,
        v_uid,
        p_file_name,
        p_file_type,
        p_file_size,
        'completed'::text,
        v_created_at,
        v_chunk_count;
END;
$$;

REVOKE ALL ON FUNCTION public.ingest_document_with_chunks(text, text, bigint, jsonb) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.ingest_document_with_chunks(text, text, bigint, jsonb) TO authenticated;

COMMIT;
