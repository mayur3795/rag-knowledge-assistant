-- Stage 9.1 Incremental Security Hardening Migration
-- Non-destructive and backward-compatible: adds table CHECK constraints,
-- server-side validation bounds in ingest_document_with_chunks, and revokes
-- unnecessary trigger-function EXECUTE privileges.

BEGIN;

-- 1. Safe table CHECK constraints (Fix 9.1-M2)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.documents'::regclass
          AND conname = 'documents_file_type_check'
    ) THEN
        ALTER TABLE public.documents
            ADD CONSTRAINT documents_file_type_check
            CHECK (file_type IN ('pdf', 'txt'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.documents'::regclass
          AND conname = 'documents_file_size_positive_check'
    ) THEN
        ALTER TABLE public.documents
            ADD CONSTRAINT documents_file_size_positive_check
            CHECK (file_size IS NULL OR file_size > 0);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.document_chunks'::regclass
          AND conname = 'document_chunks_chunk_index_nonneg_check'
    ) THEN
        ALTER TABLE public.document_chunks
            ADD CONSTRAINT document_chunks_chunk_index_nonneg_check
            CHECK (chunk_index >= 0);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.document_chunks'::regclass
          AND conname = 'document_chunks_content_nonempty_check'
    ) THEN
        ALTER TABLE public.document_chunks
            ADD CONSTRAINT document_chunks_content_nonempty_check
            CHECK (length(btrim(content)) > 0);
    END IF;
END
$$;

-- 2. Harden ingest_document_with_chunks RPC inputs server-side (Fix 9.1-M2)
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
    v_clean_name text := btrim(COALESCE(p_file_name, ''));
    v_doc_id uuid;
    v_created_at timestamptz;
    v_chunk_count integer;
    v_total_chunks integer;
    v_invalid_chunk_count integer;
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

    IF p_chunks IS NULL OR jsonb_typeof(p_chunks) <> 'array' THEN
        RAISE EXCEPTION 'Invalid payload: chunks must be a JSON array.'
            USING ERRCODE = '22023';
    END IF;

    v_total_chunks := jsonb_array_length(p_chunks);
    IF v_total_chunks < 1 OR v_total_chunks > 2000 THEN
        RAISE EXCEPTION 'Invalid payload: chunk count must be between 1 and 2000.'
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

    INSERT INTO public.documents (user_id, file_name, file_type, file_size, status)
    VALUES (v_uid, v_clean_name, p_file_type, p_file_size, 'processing')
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
        v_clean_name,
        p_file_type,
        p_file_size,
        'completed'::text,
        v_created_at,
        v_chunk_count;
END;
$$;

REVOKE ALL ON FUNCTION public.ingest_document_with_chunks(text, text, bigint, jsonb) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.ingest_document_with_chunks(text, text, bigint, jsonb) TO authenticated;

-- 3. Revoke unnecessary direct EXECUTE privileges on trigger functions (Fix 9.1-L1)
REVOKE ALL ON FUNCTION public.handle_new_user() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.protect_user_profile_columns() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.prevent_document_owner_change() FROM PUBLIC, anon, authenticated;

COMMIT;
