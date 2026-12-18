"""Unit tests for the token-aware chunking engine."""

from __future__ import annotations

import unittest

from src.models.document import ExtractedDocument, ExtractedPage
from src.services.chunking_service import (
    ChunkingConfig,
    ChunkingError,
    chunk_document,
)


def _word_token_counter(text: str) -> int:
    """Simple deterministic whitespace word counter for fast unit tests."""
    return len(text.split())


class TestChunkingService(unittest.TestCase):
    """Tests for `chunk_document` and `ChunkingConfig`."""

    def test_invalid_chunking_config_rejected(self) -> None:
        with self.assertRaises(ChunkingError):
            ChunkingConfig(chunk_size=0, chunk_overlap=0)
        with self.assertRaises(ChunkingError):
            ChunkingConfig(chunk_size=100, chunk_overlap=-1)
        with self.assertRaises(ChunkingError):
            ChunkingConfig(chunk_size=100, chunk_overlap=100)

    def test_short_document_produces_single_chunk(self) -> None:
        doc = ExtractedDocument(
            file_name="short.txt",
            file_type="txt",
            file_size=40,
            pages=[ExtractedPage(page_number=1, text="Short text document.")],
        )
        chunks = chunk_document(
            doc,
            ChunkingConfig(chunk_size=50, chunk_overlap=10),
            token_counter=_word_token_counter,
        )
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].chunk_index, 0)
        self.assertEqual(chunks[0].page_number, 1)
        self.assertEqual(chunks[0].content, "Short text document.")
        self.assertFalse(chunks[0].metadata["spans_multiple_pages"])

    def test_chunk_overlap_and_deterministic_indexing(self) -> None:
        paragraphs = [
            " ".join(f"p{i}w{j}" for j in range(10))
            for i in range(6)
        ]
        doc = ExtractedDocument(
            file_name="long.txt",
            file_type="txt",
            file_size=500,
            pages=[ExtractedPage(page_number=1, text="\n\n".join(paragraphs))],
        )
        chunks = chunk_document(
            doc,
            ChunkingConfig(chunk_size=25, chunk_overlap=10),
            token_counter=_word_token_counter,
        )

        self.assertGreater(len(chunks), 2)
        self.assertEqual([c.chunk_index for c in chunks], list(range(len(chunks))))
        for chunk in chunks:
            self.assertLessEqual(_word_token_counter(chunk.content), 25)
            self.assertTrue(chunk.content.strip())

        # Verify overlap exists between adjacent chunks without identical duplicates.
        for prev, curr in zip(chunks, chunks[1:]):
            self.assertNotEqual(prev.content, curr.content)
            prev_words = set(prev.content.split())
            curr_words = set(curr.content.split())
            self.assertTrue(prev_words & curr_words)

    def test_multipage_chunk_tracks_all_spanned_pages(self) -> None:
        doc = ExtractedDocument(
            file_name="multi.pdf",
            file_type="pdf",
            file_size=300,
            pages=[
                ExtractedPage(page_number=1, text="Page one alpha beta gamma delta."),
                ExtractedPage(page_number=2, text="Page two epsilon zeta eta theta."),
                ExtractedPage(
                    page_number=3,
                    text=" ".join(f"p3w{i}" for i in range(12)),
                ),
            ],
        )
        chunks = chunk_document(
            doc,
            ChunkingConfig(chunk_size=14, chunk_overlap=0),
            token_counter=_word_token_counter,
        )

        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0].page_number, 1)
        self.assertEqual(chunks[0].metadata["page_numbers"], [1, 2])
        self.assertTrue(chunks[0].metadata["spans_multiple_pages"])
        self.assertEqual(chunks[1].page_number, 3)
        self.assertEqual(chunks[1].metadata["page_numbers"], [3])
        self.assertFalse(chunks[1].metadata["spans_multiple_pages"])

    def test_never_splits_in_middle_of_words(self) -> None:
        long_sentence = " ".join(f"word{i}" for i in range(30))
        doc = ExtractedDocument(
            file_name="words.txt",
            file_type="txt",
            file_size=200,
            pages=[ExtractedPage(page_number=1, text=long_sentence)],
        )
        chunks = chunk_document(
            doc,
            ChunkingConfig(chunk_size=10, chunk_overlap=2),
            token_counter=_word_token_counter,
        )
        for chunk in chunks:
            for token in chunk.content.split():
                self.assertRegex(token, r"^word\d+$")

    def test_empty_document_raises_chunking_error(self) -> None:
        doc = ExtractedDocument(
            file_name="empty.txt",
            file_type="txt",
            file_size=0,
            pages=[ExtractedPage(page_number=1, text="   ")],
        )
        with self.assertRaises(ChunkingError):
            chunk_document(doc, token_counter=_word_token_counter)

    def test_cached_tokenizer_max_length_is_never_mutated(self) -> None:
        from unittest.mock import MagicMock, patch
        from src.services.chunking_service import _load_hf_tokenizer

        fake_tok = MagicMock()
        fake_tok.model_max_length = 256
        _load_hf_tokenizer.cache_clear()
        with patch("src.services.embedding_service.get_cached_tokenizer", return_value=fake_tok):
            loaded = _load_hf_tokenizer("sentence-transformers/all-MiniLM-L6-v2", ".cache/models")
        self.assertIs(loaded, fake_tok)
        self.assertEqual(fake_tok.model_max_length, 256)
        _load_hf_tokenizer.cache_clear()


if __name__ == "__main__":
    unittest.main()
