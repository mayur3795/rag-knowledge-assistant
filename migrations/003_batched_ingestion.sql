-- Stage 9.3 Non-Destructive Batched Ingestion RPCs
-- Supports chunk batching (e.g. 100 chunks/batch) for large documents while
-- keeping partial documents in 'processing' status (hidden from RAG retrieval)
-- until completion or RLS-enforced rollback/deletion.

BEGIN;

CREATE OR REPLACE FUNCTION public.begin_document_ingestion(
    p_file_name text,
    p_file_type text,
    p_file_size bigint
)
RETURNS TABLE (
    id uuid,
    user_id uuid,
    file_name text,
    file_type text,
    file_size bigint,
    status text,
    created_at timestamptz
)
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_uid uuid := auth.uid();
    v_clean_name text := btrim(COALESCE(p_file_name, ''));
    v_doc_id uuid;
    v_created_at timestamptz;
BEGIN
    IF v_uid IS NULL OR NOT public.current_user_is_active() THEN
        RAISE EXCEPTION 'Unauthorized: active authenticated user required.'
            USING ERRCODE = '42501';
    END IF;

    IF length(v_clean_name) < 1 OR length(v_clean_name) > 255 THEN
        RAISE EXCEPTION 'Invalid file_name: must be between 1 and 255 characters.'
            USING ERRCODE = '22023';
    END IF;

    IF p_file_type IS NULL OR p_file_type NOT IN ('pdf', 'txt') THEN
        RAISE EXCEPTION 'Invalid file_type: only pdf and txt are supported.'
            USING ERRCODE = '22023';
    END IF;

    IF p_file_size IS NULL OR p_file_size <= 0 OR p_file_size > 52428800 THEN
        RAISE EXCEPTION 'Invalid file_size: must be between 1 byte and 50 MB.'
            USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.documents (user_id, file_name, file_type, file_size, status)
    VALUES (v_uid, v_clean_name, p_file_type, p_file_size, 'processing')
    RETURNING documents.id, documents.created_at
    INTO v_doc_id, v_created_at;

    RETURN QUERY
    SELECT v_doc_id, v_uid, v_clean_name, p_file_type, p_file_size, 'processing'::text, v_created_at;
END;
$$;

REVOKE ALL ON FUNCTION public.begin_document_ingestion(text, text, bigint) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.begin_document_ingestion(text, text, bigint) TO authenticated;

CREATE OR REPLACE FUNCTION public.append_document_chunks_batch(
    p_document_id uuid,
    p_chunks jsonb
)
RETURNS integer
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_uid uuid := auth.uid();
    v_doc_status text;
    v_existing_count integer;
    v_batch_count integer;
    v_invalid_chunk_count integer;
    v_inserted integer;
BEGIN
    IF v_uid IS NULL OR NOT public.current_user_is_active() THEN
        RAISE EXCEPTION 'Unauthorized: active authenticated user required.'
            USING ERRCODE = '42501';
    END IF;

    SELECT d.status
    INTO v_doc_status
    FROM public.documents d
    WHERE d.id = p_document_id
      AND d.user_id = v_uid
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Forbidden: document not found or not owned by caller.'
            USING ERRCODE = '42501';
    END IF;

    IF v_doc_status <> 'processing' THEN
        RAISE EXCEPTION 'Invalid document state: chunks can only be appended while processing.'
            USING ERRCODE = '22023';
    END IF;

    IF p_chunks IS NULL OR jsonb_typeof(p_chunks) <> 'array' THEN
        RAISE EXCEPTION 'Invalid payload: chunks must be a JSON array.'
            USING ERRCODE = '22023';
    END IF;

    v_batch_count := jsonb_array_length(p_chunks);
    IF v_batch_count < 1 OR v_batch_count > 500 THEN
        RAISE EXCEPTION 'Invalid batch size: must contain between 1 and 500 chunks.'
            USING ERRCODE = '22023';
    END IF;

    SELECT COUNT(*)::integer
    INTO v_existing_count
    FROM public.document_chunks dc
    WHERE dc.document_id = p_document_id;

    IF (v_existing_count + v_batch_count) > 2000 THEN
        RAISE EXCEPTION 'Document exceeds maximum limit of 2000 chunks.'
            USING ERRCODE = '22023';
    END IF;

    SELECT COUNT(*)
    INTO v_invalid_chunk_count
    FROM jsonb_array_elements(p_chunks) AS elem
    WHERE jsonb_typeof(elem) <> 'object'
       OR NOT (elem ? 'chunk_index')
       OR COALESCE(elem->>'chunk_index', '') !~ '^[0-9]+$'
       OR (elem->>'chunk_index')::bigint > 2147483647
       OR length(btrim(COALESCE(elem->>'content', ''))) = 0
       OR (
           NULLIF(elem->>'page_number', '') IS NOT NULL
           AND (
               (elem->>'page_number') !~ '^[0-9]+$'
               OR (elem->>'page_number')::bigint <= 0
               OR (elem->>'page_number')::bigint > 100000
           )
       );

    IF v_invalid_chunk_count > 0 THEN
        RAISE EXCEPTION 'Invalid payload: one or more chunks have invalid index, page_number, or empty content.'
            USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.document_chunks (
        document_id,
        chunk_index,
        content,
        page_number,
        embedding,
        metadata
    )
    SELECT
        p_document_id,
        (elem->>'chunk_index')::integer,
        elem->>'content',
        NULLIF(elem->>'page_number', '')::integer,
        (elem->>'embedding')::vector(384),
        COALESCE(elem->'metadata', '{}'::jsonb)
    FROM jsonb_array_elements(p_chunks) AS elem;

    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    RETURN v_inserted;
END;
$$;

REVOKE ALL ON FUNCTION public.append_document_chunks_batch(uuid, jsonb) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.append_document_chunks_batch(uuid, jsonb) TO authenticated;

CREATE OR REPLACE FUNCTION public.complete_document_ingestion(
    p_document_id uuid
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
    v_chunk_count integer;
BEGIN
    IF v_uid IS NULL OR NOT public.current_user_is_active() THEN
        RAISE EXCEPTION 'Unauthorized: active authenticated user required.'
            USING ERRCODE = '42501';
    END IF;

    SELECT COUNT(*)::integer
    INTO v_chunk_count
    FROM public.document_chunks dc
    WHERE dc.document_id = p_document_id;

    IF v_chunk_count < 1 THEN
        RAISE EXCEPTION 'Cannot complete ingestion with zero persisted chunks.'
            USING ERRCODE = '22023';
    END IF;

    UPDATE public.documents d
    SET status = 'completed'
    WHERE d.id = p_document_id
      AND d.user_id = v_uid
      AND d.status = 'processing';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Forbidden or invalid state: document cannot be completed.'
            USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    SELECT
        d.id,
        d.user_id,
        d.file_name,
        d.file_type,
        d.file_size,
        d.status,
        d.created_at,
        v_chunk_count
    FROM public.documents d
    WHERE d.id = p_document_id
      AND d.user_id = v_uid;
END;
$$;

REVOKE ALL ON FUNCTION public.complete_document_ingestion(uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.complete_document_ingestion(uuid) TO authenticated;

COMMIT;
