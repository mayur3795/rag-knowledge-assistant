"""Unit tests for text cleaning and preprocessing."""

from __future__ import annotations

import unittest

from src.models.document import ExtractedDocument, ExtractedPage
from src.services.document_extractor import NoExtractableTextError
from src.services.text_processor import clean_extracted_document, clean_text


class TestTextProcessor(unittest.TestCase):
    """Tests for `clean_text` and `clean_extracted_document`."""

    def test_normalizes_whitespace_and_preserves_paragraphs(self) -> None:
        raw = "Line   one.\r\n\r\n\r\nLine\t\ttwo.\x00\rLine three.   "
        cleaned = clean_text(raw)
        self.assertEqual(cleaned, "Line one.\n\nLine two.\nLine three.")

    def test_preserves_technical_symbols_urls_code_and_math(self) -> None:
        raw = (
            "Visit https://example.com/docs?q=rag&v=1.2 for details.\n\n"
            "Formula: E = mc^2, accuracy >= 99.5%.\n\n"
            "Code: def score(a, b): return (a + b) / 2"
        )
        cleaned = clean_text(raw)
        self.assertIn("https://example.com/docs?q=rag&v=1.2", cleaned)
        self.assertIn("E = mc^2, accuracy >= 99.5%.", cleaned)
        self.assertIn("def score(a, b): return (a + b) / 2", cleaned)

    def test_clean_extracted_document_drops_empty_pages(self) -> None:
        doc = ExtractedDocument(
            file_name="test.pdf",
            file_type="pdf",
            file_size=100,
            pages=[
                ExtractedPage(page_number=1, text="  Hello   world  "),
                ExtractedPage(page_number=2, text=" \x00 \r\n "),
                ExtractedPage(page_number=3, text="Page   three."),
            ],
        )
        cleaned = clean_extracted_document(doc)
        self.assertEqual(cleaned.page_count, 2)
        self.assertEqual([p.page_number for p in cleaned.pages], [1, 3])
        self.assertEqual(cleaned.pages[0].text, "Hello world")

    def test_clean_extracted_document_raises_when_all_pages_empty(self) -> None:
        doc = ExtractedDocument(
            file_name="empty.txt",
            file_type="txt",
            file_size=10,
            pages=[ExtractedPage(page_number=1, text="\x00   \n\n")],
        )
        with self.assertRaises(NoExtractableTextError):
            clean_extracted_document(doc)


if __name__ == "__main__":
    unittest.main()
