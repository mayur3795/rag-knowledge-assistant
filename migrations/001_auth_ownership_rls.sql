-- Phase 8 Incremental Migration: User Profiles, Document Ownership, Strict RLS, and Secure RPCs
-- Backward-compatible: preserves existing tables, extensions, and HNSW index.

BEGIN;

-- 1. User profiles table (roles managed server-side; never user-editable)
CREATE TABLE IF NOT EXISTS public.user_profiles (
    id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    email text NOT NULL,
    full_name text NOT NULL DEFAULT '',
    role text NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_user_profiles_email ON public.user_profiles (email);

ALTER TABLE public.user_profiles ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.user_profiles FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.user_profiles TO authenticated;
GRANT UPDATE (full_name) ON public.user_profiles TO authenticated;
GRANT ALL ON public.user_profiles TO postgres, service_role;

-- 2. Trusted zero-argument role & active-status helpers (cannot probe arbitrary UUIDs)
CREATE OR REPLACE FUNCTION public.current_user_is_active()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT CASE
        WHEN auth.uid() IS NULL THEN false
        ELSE EXISTS (
            SELECT 1
            FROM public.user_profiles
            WHERE id = auth.uid()
              AND is_active = true
        )
    END;
$$;

CREATE OR REPLACE FUNCTION public.current_user_is_admin()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT CASE
        WHEN auth.uid() IS NULL THEN false
        ELSE EXISTS (
            SELECT 1
            FROM public.user_profiles
            WHERE id = auth.uid()
              AND role = 'admin'
              AND is_active = true
        )
    END;
$$;

REVOKE ALL ON FUNCTION public.current_user_is_active() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.current_user_is_active() TO authenticated, postgres, service_role;

REVOKE ALL ON FUNCTION public.current_user_is_admin() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.current_user_is_admin() TO authenticated, postgres, service_role;

-- 3. Automatic profile provisioning on Supabase Auth signup (always defaults to role='user')
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    INSERT INTO public.user_profiles (id, email, full_name, role, is_active)
    VALUES (
        NEW.id,
        COALESCE(NEW.email, ''),
        COALESCE(NEW.raw_user_meta_data->>'full_name', ''),
        'user',
        true
    )
    ON CONFLICT (id) DO NOTHING;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;
CREATE TRIGGER on_auth_user_created
    AFTER INSERT ON auth.users
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_new_user();

-- 4. Prevent ordinary users from modifying protected profile columns
CREATE OR REPLACE FUNCTION public.protect_user_profile_columns()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
    NEW.updated_at := now();
    IF current_user IN ('authenticated', 'anon') THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.email IS DISTINCT FROM OLD.email
           OR NEW.role IS DISTINCT FROM OLD.role
           OR NEW.is_active IS DISTINCT FROM OLD.is_active THEN
            RAISE EXCEPTION 'Forbidden: protected profile attributes cannot be modified.'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_protect_user_profile_columns ON public.user_profiles;
CREATE TRIGGER trg_protect_user_profile_columns
    BEFORE UPDATE ON public.user_profiles
    FOR EACH ROW
    EXECUTE FUNCTION public.protect_user_profile_columns();

DROP POLICY IF EXISTS user_profiles_select_own ON public.user_profiles;
CREATE POLICY user_profiles_select_own
    ON public.user_profiles
    FOR SELECT
    TO authenticated
    USING (id = auth.uid());

DROP POLICY IF EXISTS user_profiles_update_own ON public.user_profiles;
CREATE POLICY user_profiles_update_own
    ON public.user_profiles
    FOR UPDATE
    TO authenticated
    USING (id = auth.uid() AND public.current_user_is_active())
    WITH CHECK (id = auth.uid() AND public.current_user_is_active());

-- 5. Add user ownership to public.documents (nullable for safe legacy isolation; enforced on insert)
ALTER TABLE public.documents
    ADD COLUMN IF NOT EXISTS user_id uuid REFERENCES auth.users(id) ON DELETE CASCADE;

ALTER TABLE public.documents
    ALTER COLUMN user_id SET DEFAULT auth.uid();

CREATE INDEX IF NOT EXISTS idx_documents_user_id ON public.documents (user_id);

CREATE OR REPLACE FUNCTION public.prevent_document_owner_change()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
    IF current_user IN ('authenticated', 'anon') AND NEW.user_id IS DISTINCT FROM OLD.user_id THEN
        RAISE EXCEPTION 'Forbidden: document ownership is immutable.'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_document_owner_change ON public.documents;
CREATE TRIGGER trg_prevent_document_owner_change
    BEFORE UPDATE ON public.documents
    FOR EACH ROW
    EXECUTE FUNCTION public.prevent_document_owner_change();

ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.documents FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.documents TO authenticated;
GRANT ALL ON public.documents TO postgres, service_role;

DROP POLICY IF EXISTS documents_select_own ON public.documents;
CREATE POLICY documents_select_own
    ON public.documents
    FOR SELECT
    TO authenticated
    USING (
        user_id IS NOT NULL
        AND user_id = auth.uid()
        AND public.current_user_is_active()
    );

DROP POLICY IF EXISTS documents_insert_own ON public.documents;
CREATE POLICY documents_insert_own
    ON public.documents
    FOR INSERT
    TO authenticated
    WITH CHECK (
        user_id IS NOT NULL
        AND user_id = auth.uid()
        AND public.current_user_is_active()
    );

DROP POLICY IF EXISTS documents_update_own ON public.documents;
CREATE POLICY documents_update_own
    ON public.documents
    FOR UPDATE
    TO authenticated
    USING (
        user_id IS NOT NULL
        AND user_id = auth.uid()
        AND public.current_user_is_active()
    )
    WITH CHECK (
        user_id IS NOT NULL
        AND user_id = auth.uid()
        AND public.current_user_is_active()
    );

DROP POLICY IF EXISTS documents_delete_own ON public.documents;
CREATE POLICY documents_delete_own
    ON public.documents
    FOR DELETE
    TO authenticated
    USING (
        user_id IS NOT NULL
        AND user_id = auth.uid()
        AND public.current_user_is_active()
    );

-- 6. Strict ownership-derived RLS on public.document_chunks
ALTER TABLE public.document_chunks ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.document_chunks FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.document_chunks TO authenticated;
GRANT ALL ON public.document_chunks TO postgres, service_role;

DROP POLICY IF EXISTS document_chunks_select_own ON public.document_chunks;
CREATE POLICY document_chunks_select_own
    ON public.document_chunks
    FOR SELECT
    TO authenticated
    USING (
        public.current_user_is_active()
        AND EXISTS (
            SELECT 1
            FROM public.documents d
            WHERE d.id = document_chunks.document_id
              AND d.user_id IS NOT NULL
              AND d.user_id = auth.uid()
        )
    );

DROP POLICY IF EXISTS document_chunks_insert_own ON public.document_chunks;
CREATE POLICY document_chunks_insert_own
    ON public.document_chunks
    FOR INSERT
    TO authenticated
    WITH CHECK (
        public.current_user_is_active()
        AND EXISTS (
            SELECT 1
            FROM public.documents d
            WHERE d.id = document_chunks.document_id
              AND d.user_id IS NOT NULL
              AND d.user_id = auth.uid()
        )
    );

DROP POLICY IF EXISTS document_chunks_update_own ON public.document_chunks;
CREATE POLICY document_chunks_update_own
    ON public.document_chunks
    FOR UPDATE
    TO authenticated
    USING (
        public.current_user_is_active()
        AND EXISTS (
            SELECT 1
            FROM public.documents d
            WHERE d.id = document_chunks.document_id
              AND d.user_id IS NOT NULL
              AND d.user_id = auth.uid()
        )
    )
    WITH CHECK (
        public.current_user_is_active()
        AND EXISTS (
            SELECT 1
            FROM public.documents d
            WHERE d.id = document_chunks.document_id
              AND d.user_id IS NOT NULL
              AND d.user_id = auth.uid()
        )
    );

DROP POLICY IF EXISTS document_chunks_delete_own ON public.document_chunks;
CREATE POLICY document_chunks_delete_own
    ON public.document_chunks
    FOR DELETE
    TO authenticated
    USING (
        public.current_user_is_active()
        AND EXISTS (
            SELECT 1
            FROM public.documents d
            WHERE d.id = document_chunks.document_id
              AND d.user_id IS NOT NULL
              AND d.user_id = auth.uid()
        )
    );

-- 7. Atomic SECURITY INVOKER RPC for document + chunk ingestion (strictly RLS-enforced)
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

-- 8. User-scoped SECURITY INVOKER RPC for pgvector semantic search (strictly RLS-enforced)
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

    -- Ensure pgvector 0.8+ HNSW keeps scanning across RLS-filtered tenant rows.
    SET LOCAL hnsw.iterative_scan = strict_order;
    v_candidate_limit := LEAST(GREATEST(match_count * 3, match_count), 30);

    RETURN QUERY
    WITH user_candidates AS (
        SELECT
            dc.document_id,
            dc.chunk_index,
            dc.content,
            dc.page_number,
            dc.metadata,
            (dc.embedding <=> query_embedding)::double precision AS cosine_distance
        FROM public.document_chunks dc
        WHERE (filter_document_id IS NULL OR dc.document_id = filter_document_id)
        ORDER BY dc.embedding <=> query_embedding ASC
        LIMIT v_candidate_limit
    )
    SELECT
        d.id AS document_id,
        d.file_name,
        uc.chunk_index,
        uc.content,
        uc.page_number,
        uc.metadata,
        uc.cosine_distance
    FROM user_candidates uc
    JOIN public.documents d ON d.id = uc.document_id
    WHERE d.status = 'completed'
      AND d.user_id = v_uid
      AND (1.0 - uc.cosine_distance) >= similarity_threshold
    ORDER BY uc.cosine_distance ASC
    LIMIT match_count;
END;
$$;

REVOKE ALL ON FUNCTION public.match_document_chunks(vector, integer, double precision, uuid) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.match_document_chunks(vector, integer, double precision, uuid) TO authenticated;

-- 9. Helper RPC for listing user documents with chunk counts under RLS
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

-- 10. Trusted Admin RPCs (explicitly do NOT access private user document content)
CREATE OR REPLACE FUNCTION public.admin_list_users()
RETURNS TABLE (
    id uuid,
    email text,
    full_name text,
    role text,
    is_active boolean,
    created_at timestamptz,
    updated_at timestamptz
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF NOT public.current_user_is_admin() THEN
        RAISE EXCEPTION 'Forbidden: administrator privileges required.'
            USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    SELECT
        up.id,
        up.email,
        up.full_name,
        up.role,
        up.is_active,
        up.created_at,
        up.updated_at
    FROM public.user_profiles up
    ORDER BY up.created_at DESC;
END;
$$;

REVOKE ALL ON FUNCTION public.admin_list_users() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.admin_list_users() TO authenticated;

CREATE OR REPLACE FUNCTION public.admin_set_user_active(
    target_user_id uuid,
    active boolean
)
RETURNS TABLE (
    id uuid,
    email text,
    full_name text,
    role text,
    is_active boolean,
    created_at timestamptz,
    updated_at timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF NOT public.current_user_is_admin() THEN
        RAISE EXCEPTION 'Forbidden: administrator privileges required.'
            USING ERRCODE = '42501';
    END IF;

    IF target_user_id = auth.uid() THEN
        RAISE EXCEPTION 'Forbidden: administrators cannot disable or modify their own active status.'
            USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    UPDATE public.user_profiles up
    SET is_active = active,
        updated_at = now()
    WHERE up.id = target_user_id
    RETURNING
        up.id,
        up.email,
        up.full_name,
        up.role,
        up.is_active,
        up.created_at,
        up.updated_at;
END;
$$;

REVOKE ALL ON FUNCTION public.admin_set_user_active(uuid, boolean) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.admin_set_user_active(uuid, boolean) TO authenticated;

COMMIT;
