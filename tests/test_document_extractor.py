"""Unit tests for document validation and PDF/TXT extraction."""

from __future__ import annotations

import unittest

import pymupdf

from src.services.document_extractor import (
    CorruptedPDFError,
    DocumentValidationError,
    EmptyDocumentError,
    FileTooLargeError,
    InvalidTextEncodingError,
    NoExtractableTextError,
    PasswordProtectedPDFError,
    UnsupportedFileTypeError,
    extract_document,
    sanitize_filename,
)


def _make_pdf_bytes(
    pages_text: list[str],
    *,
    password: str | None = None,
) -> bytes:
    """Create an in-memory PDF document using PyMuPDF."""
    doc = pymupdf.open()
    try:
        for text in pages_text:
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        if password is not None:
            return doc.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="owner-pw",
                user_pw=password,
            )
        return doc.tobytes()
    finally:
        doc.close()


class TestDocumentExtractor(unittest.TestCase):
    """Positive and negative tests for `extract_document` and validation."""

    def test_valid_txt_upload_with_utf8_bom(self) -> None:
        raw = "\ufeffMini Knowledge AI\n\nFirst paragraph.".encode("utf-8")
        doc = extract_document("notes.txt", raw)

        self.assertEqual(doc.file_name, "notes.txt")
        self.assertEqual(doc.file_type, "txt")
        self.assertEqual(doc.file_size, len(raw))
        self.assertEqual(doc.page_count, 1)
        self.assertEqual(doc.pages[0].page_number, 1)
        self.assertTrue(doc.pages[0].text.startswith("Mini Knowledge AI"))

    def test_valid_multipage_pdf_extraction_ignores_blank_pages(self) -> None:
        pdf_bytes = _make_pdf_bytes(["Page one content.", "", "Page three content."])
        doc = extract_document("sample.pdf", pdf_bytes)

        self.assertEqual(doc.file_name, "sample.pdf")
        self.assertEqual(doc.file_type, "pdf")
        self.assertEqual(doc.page_count, 2)
        self.assertEqual([p.page_number for p in doc.pages], [1, 3])
        self.assertIn("Page one content.", doc.pages[0].text)
        self.assertIn("Page three content.", doc.pages[1].text)

    def test_sanitize_filename_prevents_path_traversal(self) -> None:
        self.assertEqual(sanitize_filename("../../secrets/guide.pdf"), "guide.pdf")
        self.assertEqual(sanitize_filename(r"C:\Users\alice\notes.txt"), "notes.txt")
        with self.assertRaises(DocumentValidationError):
            sanitize_filename("../..")

    def test_unsupported_file_type_rejected(self) -> None:
        with self.assertRaises(UnsupportedFileTypeError):
            extract_document("malware.exe", b"MZ...")
        with self.assertRaises(UnsupportedFileTypeError):
            extract_document("report.docx", b"PK...")

    def test_empty_file_rejected(self) -> None:
        with self.assertRaises(EmptyDocumentError):
            extract_document("empty.txt", b"")

    def test_oversized_file_rejected(self) -> None:
        with self.assertRaises(FileTooLargeError):
            extract_document("big.txt", b"a" * 2048, max_file_size_bytes=1024)

    def test_corrupted_pdf_rejected(self) -> None:
        with self.assertRaises(CorruptedPDFError):
            extract_document("fake.pdf", b"not a pdf at all")
        with self.assertRaises(CorruptedPDFError):
            extract_document("broken.pdf", b"%PDF-1.7\n%%corrupted-stream-bytes")

    def test_password_protected_pdf_rejected(self) -> None:
        locked_pdf = _make_pdf_bytes(["Secret page"], password="user123")
        with self.assertRaises(PasswordProtectedPDFError):
            extract_document("locked.pdf", locked_pdf)

    def test_pdf_with_no_extractable_text_rejected(self) -> None:
        blank_pdf = _make_pdf_bytes(["", "   "])
        with self.assertRaises(NoExtractableTextError):
            extract_document("blank.pdf", blank_pdf)

    def test_invalid_txt_encoding_rejected(self) -> None:
        with self.assertRaises(InvalidTextEncodingError):
            extract_document("bad_encoding.txt", b"\xff\xfe\xfa\xfb")
        with self.assertRaises(InvalidTextEncodingError):
            extract_document("binary.txt", b"hello\x00world")

    def test_whitespace_only_txt_rejected(self) -> None:
        with self.assertRaises(NoExtractableTextError):
            extract_document("spaces.txt", b"   \r\n\t  ")

    def test_filename_strips_xml_markup_and_pdf_skips_disk_tempdir(self) -> None:
        from unittest.mock import patch
        from src.services.document_extractor import DocumentResourceLimitError

        self.assertEqual(sanitize_filename('evil"<tag>\'.pdf'), "eviltag.pdf")
        long_name = ("x" * 300) + ".pdf"
        self.assertLessEqual(len(sanitize_filename(long_name)), 255)

        pdf_bytes = _make_pdf_bytes(["In-memory extraction works."])
        with patch("tempfile.TemporaryDirectory", side_effect=AssertionError("Must not write PDF to disk")):
            doc = extract_document("clean.pdf", pdf_bytes)
        self.assertEqual(doc.page_count, 1)

        # Page limit & text char limit enforced (Fix 9.1-M4)
        three_page_pdf = _make_pdf_bytes(["Page 1 text.", "Page 2 text.", "Page 3 text."])
        with self.assertRaises(DocumentResourceLimitError):
            extract_document("many_pages.pdf", three_page_pdf, max_pdf_pages=2)
        with self.assertRaises(DocumentResourceLimitError):
            extract_document("large_text.txt", b"A" * 100, max_extracted_chars=50)


if __name__ == "__main__":
    unittest.main()
