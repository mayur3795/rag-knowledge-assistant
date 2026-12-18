"""Comprehensive Stage 9.3 tests for resource limits, binary blocking, chunk caps, and batched rollback."""

from __future__ import annotations

import os
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf
import streamlit as st
from streamlit.testing.v1 import AppTest

from src.config import ConfigurationError, ResourceLimitsConfig, load_resource_limits_config
from src.exceptions import DatabaseTimeoutError
from src.models.auth import AuthSession, UserProfile
from src.models.document import DocumentChunk, ExtractedDocument, ExtractedPage
from src.repositories.document_repository import DocumentRepository
from src.services.chunking_service import ChunkingConfig, ChunkingError, chunk_document
from src.services.document_extractor import (
    DocumentResourceLimitError,
    FileTooLargeError,
    UnsupportedFileTypeError,
    extract_document,
)
from src.services.ingestion_service import IngestionService

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


def _make_session(uid: str = "11111111-1111-1111-1111-111111111111") -> AuthSession:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    return AuthSession(
        access_token="jwt-token",
        refresh_token="ref-token",
        expires_at=int(time.time()) + 3600,
        user_id=uid,
        email="alice@example.com",
        profile=UserProfile(
            id=uid,
            email="alice@example.com",
            full_name="Alice",
            role="user",
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    )


def _make_pdf(pages_text: list[str]) -> bytes:
    doc = pymupdf.open()
    try:
        for text in pages_text:
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        return doc.tobytes()
    finally:
        doc.close()


class TestStage93ResourceManagement(unittest.TestCase):
    """Positive and negative Stage 9.3 tests for file processing and resource safety."""

    def setUp(self) -> None:
        st.cache_resource.clear()

    def test_centralized_resource_limits_defaults_and_startup_validation(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            cfg = load_resource_limits_config(load_env=False)
        self.assertEqual(cfg.max_upload_size_bytes, 10 * 1024 * 1024)
        self.assertEqual(cfg.max_pdf_pages, 200)
        self.assertEqual(cfg.max_extracted_text_chars, 500_000)
        self.assertEqual(cfg.max_chunks_per_document, 2000)
        self.assertEqual(cfg.chunk_batch_size, 100)
        self.assertEqual(cfg.max_filename_length, 255)

        invalid_envs = [
            {"MAX_UPLOAD_SIZE_MB": "0"},
            {"MAX_UPLOAD_SIZE_MB": "51"},
            {"MAX_UPLOAD_SIZE_MB": "10", "MAX_TXT_SIZE_MB": "12"},
            {"MAX_PDF_PAGES": "201"},
            {"MAX_EXTRACTED_TEXT_CHARS": "500001"},
            {"MAX_CHUNKS_PER_DOCUMENT": "2001"},
            {"CHUNK_BATCH_SIZE": "501"},
            {"MAX_PDF_PAGES": "invalid"},
        ]
        for env in invalid_envs:
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ConfigurationError, msg=f"Expected rejection for {env}"):
                    load_resource_limits_config(load_env=False)

    def test_disguised_executables_archives_and_txt_size_limit_rejected(self) -> None:
        disguised_payloads = [
            ("evil.txt", b"MZ\x90\x00PE executable bytes"),
            ("evil.pdf", b"MZ\x90\x00%PDF-1.7 polyglot"),
            ("linux.txt", b"\x7fELF\x02\x01\x01"),
            ("zip_renamed.txt", b"PK\x03\x04zip archive content"),
            ("gzip.pdf", b"\x1f\x8b\x08\x00%PDF-1.4"),
        ]
        for name, payload in disguised_payloads:
            with self.assertRaises(UnsupportedFileTypeError, msg=f"Expected block for {name}"):
                extract_document(name, payload)

        with self.assertRaises(FileTooLargeError):
            extract_document(
                "notes.txt",
                b"A" * 2048,
                max_file_size_bytes=10_000,
                max_txt_size_bytes=1024,
            )

    def test_pdf_stops_early_on_page_and_char_limits(self) -> None:
        pdf_4_pages = _make_pdf(["Page 1 text", "Page 2 text", "Page 3 text", "Page 4 text"])
        with self.assertRaises(DocumentResourceLimitError):
            extract_document("four.pdf", pdf_4_pages, max_pdf_pages=3)

        pdf_long = _make_pdf(["Alpha " * 30, "Beta " * 30])
        with self.assertRaises(DocumentResourceLimitError):
            extract_document("long.pdf", pdf_long, max_extracted_chars=120)

    def test_chunk_count_limit_blocks_before_embedding_in_ingestion(self) -> None:
        doc = ExtractedDocument(
            file_name="dense.txt",
            file_type="txt",
            file_size=500,
            pages=[
                ExtractedPage(
                    page_number=1,
                    text="\n\n".join(" ".join(f"w{i}_{j}" for j in range(15)) for i in range(6)),
                )
            ],
        )
        with self.assertRaises(ChunkingError):
            chunk_document(
                doc,
                ChunkingConfig(chunk_size=20, chunk_overlap=0),
                token_counter=lambda t: len(t.split()),
                max_chunks=2,
            )

        mock_emb = MagicMock()
        mock_emb.expected_dimension = 384
        mock_repo = MagicMock()
        mock_repo.find_completed_document.return_value = None

        limits = ResourceLimitsConfig(max_chunks_per_document=2)
        ing = IngestionService(
            embedding_service=mock_emb,
            repository=mock_repo,
            auth_validator=lambda s: s,  # type: ignore[arg-type]
            chunking_config=ChunkingConfig(chunk_size=10, chunk_overlap=0),
            resource_limits=limits,
        )
        res = ing.ingest_document(
            "dense.txt",
            ("\n\n".join("word " * 12 for _ in range(5))).encode("utf-8"),
            auth_session=_make_session(),
        )
        self.assertEqual(res.status, "failed")
        self.assertIn("maximum allowed 2 chunks", res.error_message or "")
        mock_emb.embed_texts.assert_not_called()
        mock_repo.save_document_with_chunks.assert_not_called()

    def test_batched_repository_persistence_and_partial_failure_cleanup(self) -> None:
        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).isoformat()
        chunks = [
            DocumentChunk(chunk_index=i, content=f"Chunk {i}", page_number=1, metadata={"page_numbers": [1]})
            for i in range(5)
        ]
        embeddings = [[0.01] * 384 for _ in range(5)]

        # Positive batched path: 5 chunks with batch_size=2 -> begin + 3 append batches + complete
        mock_rest = MagicMock()
        mock_rest.rpc.side_effect = [
            [{"id": "doc-batch-1"}],
            2,
            2,
            1,
            [
                {
                    "id": "doc-batch-1",
                    "file_name": "big.pdf",
                    "file_type": "pdf",
                    "file_size": 5000,
                    "status": "completed",
                    "created_at": now,
                    "chunk_count": 5,
                }
            ],
        ]
        repo = DocumentRepository(rest_client=mock_rest, chunk_batch_size=2)
        saved = repo.save_document_with_chunks(
            _make_session(),
            file_name="big.pdf",
            file_type="pdf",
            file_size=5000,
            chunks=chunks,
            embeddings=embeddings,
        )
        self.assertEqual(saved.chunk_count, 5)
        rpc_names = [call[0][1] for call in mock_rest.rpc.call_args_list]
        self.assertEqual(
            rpc_names,
            [
                "begin_document_ingestion",
                "append_document_chunks_batch",
                "append_document_chunks_batch",
                "append_document_chunks_batch",
                "complete_document_ingestion",
            ],
        )

        # Negative partial batch failure: batch 2 times out -> deletes processing doc for rollback!
        orphan_id = "33333333-3333-3333-3333-333333333333"
        mock_rest_fail = MagicMock()
        mock_rest_fail.rpc.side_effect = [
            [{"id": orphan_id}],
            2,
            DatabaseTimeoutError("batch 2 timeout"),
        ]
        mock_rest_fail.request.return_value = [{"id": orphan_id}]
        repo_fail = DocumentRepository(rest_client=mock_rest_fail, chunk_batch_size=2)
        with self.assertRaises(DatabaseTimeoutError):
            repo_fail.save_document_with_chunks(
                _make_session(),
                file_name="big.pdf",
                file_type="pdf",
                file_size=5000,
                chunks=chunks,
                embeddings=embeddings,
            )
        mock_rest_fail.request.assert_called_once()
        self.assertEqual(mock_rest_fail.request.call_args[0][1], "DELETE")
        self.assertEqual(mock_rest_fail.request.call_args[1]["params"], {"id": f"eq.{orphan_id}"})

    def test_ui_fails_safely_on_invalid_resource_limits_config(self) -> None:
        sess = _make_session()
        mock_auth = MagicMock()
        mock_auth.validate_session.return_value = sess

        with (
            patch.dict(os.environ, {"MAX_UPLOAD_SIZE_MB": "99"}, clear=False),
            patch("app.load_resource_limits_config", side_effect=ConfigurationError("MAX_UPLOAD_SIZE_MB must be > 0 and <= 50 MB.")),
            patch("src.services.auth_service.AuthService", return_value=mock_auth),
            patch("src.services.embedding_service.EmbeddingService", return_value=MagicMock()),
        ):
            at = AppTest.from_file(APP_PATH)
            at.session_state["auth_session"] = sess
            at.session_state["auth_session_validated_at"] = time.monotonic()
            at.run(timeout=15)

        self.assertFalse(at.exception)
        self.assertTrue(any("resource configuration error" in e.value.lower() for e in at.error))


if __name__ == "__main__":
    unittest.main()
