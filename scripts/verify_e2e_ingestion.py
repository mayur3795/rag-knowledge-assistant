"""Live end-to-end integration verification for the document ingestion pipeline.

Creates a clearly identified synthetic multi-page PDF in memory, runs the full
ingestion pipeline (extraction -> cleaning -> chunking -> local CPU embedding ->
Supabase persistence), verifies stored database rows and vector dimensions, tests
duplicate detection, and safely deletes only the synthetic test document.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.database import db_connection
from src.services.ingestion_service import IngestionService

SYNTHETIC_TEST_FILENAME = "__e2e_test_mini_knowledge_ai__.pdf"


def _build_synthetic_pdf() -> bytes:
    """Generate a synthetic 2-page PDF in memory."""
    doc = pymupdf.open()
    try:
        page1 = doc.new_page()
        page1.insert_text(
            (72, 72),
            (
                "Mini Knowledge AI Phase 5 Integration Test.\n\n"
                "Page one verifies PyMuPDF extraction, whitespace preprocessing, "
                "token-aware chunking, and local CPU embedding generation."
            ),
        )
        page2 = doc.new_page()
        page2.insert_text(
            (72, 72),
            (
                "Page two verifies multi-page metadata tracking, pgvector persistence "
                "with 384-dimensional normalized vectors, and transaction safety."
            ),
        )
        return doc.tobytes()
    finally:
        doc.close()


def run_e2e_verification() -> int:
    """Execute live E2E ingestion, verify persisted records, and clean up safely."""
    service = IngestionService()
    pdf_bytes = _build_synthetic_pdf()
    created_doc_id: str | None = None

    try:
        print("[STEP 1] Running full ingestion pipeline on synthetic 2-page PDF...")
        result = service.ingest_document(
            SYNTHETIC_TEST_FILENAME,
            pdf_bytes,
            allow_duplicate=True,
        )
        if result.status != "completed" or not result.document_id:
            print(f"[FAIL] Ingestion failed: {result.error_message}")
            return 1

        created_doc_id = result.document_id
        print(
            f"[OK] Ingestion completed: id={created_doc_id}, "
            f"pages={result.page_count}, chunks={result.chunk_count}, "
            f"dim={result.embedding_dimension}, duration={result.duration_seconds}s"
        )

        print("[STEP 2] Verifying persisted document and vector chunks in Supabase...")
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT file_name, file_type, file_size, status
                    FROM public.documents
                    WHERE id = %s;
                    """,
                    (created_doc_id,),
                )
                doc_row = cur.fetchone()
                if not doc_row or doc_row[0] != SYNTHETIC_TEST_FILENAME or doc_row[3] != "completed":
                    print(f"[FAIL] Unexpected document row: {doc_row}")
                    return 1
                print(f"[OK] Verified public.documents row: status={doc_row[3]}, size={doc_row[2]}")

                cur.execute(
                    """
                    SELECT
                        chunk_index,
                        page_number,
                        pg_typeof(embedding)::text,
                        vector_dims(embedding),
                        metadata
                    FROM public.document_chunks
                    WHERE document_id = %s
                    ORDER BY chunk_index ASC;
                    """,
                    (created_doc_id,),
                )
                chunk_rows = cur.fetchall()
                if len(chunk_rows) != result.chunk_count:
                    print(
                        f"[FAIL] Chunk count mismatch: expected {result.chunk_count}, "
                        f"found {len(chunk_rows)}"
                    )
                    return 1

                for idx, row in enumerate(chunk_rows):
                    c_idx, p_num, vec_type, dims, meta = row
                    if c_idx != idx or vec_type != "vector" or dims != 384:
                        print(f"[FAIL] Invalid chunk row {row}")
                        return 1
                    print(
                        f"[OK] Verified chunk {c_idx}: page={p_num}, type={vec_type}({dims}), "
                        f"pages_meta={meta.get('page_numbers')}"
                    )

        print("[STEP 3] Verifying duplicate upload detection...")
        dup_result = service.ingest_document(
            SYNTHETIC_TEST_FILENAME,
            pdf_bytes,
            allow_duplicate=False,
        )
        if not dup_result.is_duplicate or dup_result.document_id != created_doc_id:
            print(f"[FAIL] Duplicate upload was not detected properly: {dup_result}")
            return 1
        print("[OK] Duplicate upload skipped safely without inserting a second document.")

        return 0
    finally:
        if created_doc_id is not None:
            print(f"[STEP 4] Cleaning up synthetic test document {created_doc_id}...")
            deleted = service.repository.delete_document(created_doc_id)
            with db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COUNT(*) FROM public.documents WHERE id = %s;",
                        (created_doc_id,),
                    )
                    remaining = cur.fetchone()[0]
            print(f"[OK] Cleanup complete (deleted={deleted}, remaining_rows={remaining}).")


if __name__ == "__main__":
    raise SystemExit(run_e2e_verification())
