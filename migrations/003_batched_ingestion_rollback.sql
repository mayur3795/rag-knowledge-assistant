-- Rollback for Stage 9.3 Batched Ingestion RPCs (003)

BEGIN;

DROP FUNCTION IF EXISTS public.complete_document_ingestion(uuid);
DROP FUNCTION IF EXISTS public.append_document_chunks_batch(uuid, jsonb);
DROP FUNCTION IF EXISTS public.begin_document_ingestion(text, text, bigint);

COMMIT;
