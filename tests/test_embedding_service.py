"""Unit tests for the local embedding generation service."""

from __future__ import annotations

import math
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

from src.services.embedding_service import (
    EmbeddingConfig,
    EmbeddingError,
    EmbeddingModelLoadError,
    EmbeddingService,
    EmptyEmbeddingInputError,
    InvalidEmbeddingError,
)


def _fake_model(dim: int = 384, vector_value: float = 0.05) -> MagicMock:
    model = MagicMock()
    model.get_embedding_dimension.return_value = dim
    model.get_sentence_embedding_dimension.return_value = dim

    def _encode(texts, **_kwargs):
        return np.array([[vector_value] * dim for _ in texts], dtype=np.float32)

    model.encode.side_effect = _encode
    return model


class TestEmbeddingService(unittest.TestCase):
    """Tests for `EmbeddingService` using lightweight mocked models."""

    def test_lazy_load_cache_and_batch_embedding(self) -> None:
        loader_calls: list[tuple[str, Path, str]] = []
        model = _fake_model(dim=384)

        def _loader(name: str, cache_dir: Path, device: str):
            loader_calls.append((name, cache_dir, device))
            return model

        service = EmbeddingService(
            EmbeddingConfig(cache_dir=Path(".cache/test_models")),
            model_loader=_loader,
        )
        # Lazy load: not loaded at initialization
        self.assertEqual(len(loader_calls), 0)

        vectors = service.embed_texts(["chunk one", "chunk two"])
        self.assertEqual(len(loader_calls), 1)
        self.assertEqual(len(vectors), 2)
        self.assertEqual(len(vectors[0]), 384)
        self.assertEqual(len(vectors[1]), 384)

        # Model cached across subsequent calls
        service.embed_texts(["chunk three"])
        self.assertEqual(len(loader_calls), 1)

    def test_empty_input_rejected(self) -> None:
        service = EmbeddingService(model_loader=lambda *_: _fake_model())
        with self.assertRaises(EmptyEmbeddingInputError):
            service.embed_texts([])
        with self.assertRaises(EmptyEmbeddingInputError):
            service.embed_texts(["valid", "   "])

    def test_model_load_failure_raises_clear_error(self) -> None:
        def _failing_loader(*_args):
            raise OSError("Model weights missing")

        service = EmbeddingService(model_loader=_failing_loader)
        with self.assertRaises(EmbeddingModelLoadError):
            service.embed_texts(["hello"])

    def test_model_dimension_mismatch_rejected(self) -> None:
        service = EmbeddingService(model_loader=lambda *_: _fake_model(dim=128))
        with self.assertRaises(InvalidEmbeddingError):
            service.embed_texts(["hello"])

    def test_non_finite_embedding_values_rejected(self) -> None:
        bad_model = _fake_model(dim=384)
        bad_model.encode.side_effect = None
        bad_model.encode.return_value = [[math.nan] * 384]

        service = EmbeddingService(model_loader=lambda *_: bad_model)
        with self.assertRaises(InvalidEmbeddingError):
            service.embed_texts(["hello"])

    def test_encode_failure_wrapped_in_embedding_error(self) -> None:
        failing_model = _fake_model(dim=384)
        failing_model.encode.side_effect = RuntimeError("CPU OOM")

        service = EmbeddingService(model_loader=lambda *_: failing_model)
        with self.assertRaises(EmbeddingError):
            service.embed_texts(["hello"])

    def test_embed_query_reuses_cached_model_and_returns_384_vector(self) -> None:
        loader_calls: list[tuple[str, Path, str]] = []
        model = _fake_model(dim=384, vector_value=0.125)

        def _loader(name: str, cache_dir: Path, device: str):
            loader_calls.append((name, cache_dir, device))
            return model

        service = EmbeddingService(model_loader=_loader)
        doc_vecs = service.embed_texts(["document chunk"])
        query_vec = service.embed_query("  What is RAG?  ")

        self.assertEqual(len(loader_calls), 1)
        self.assertEqual(len(doc_vecs[0]), 384)
        self.assertEqual(len(query_vec), 384)
        self.assertAlmostEqual(query_vec[0], 0.125, places=6)

        with self.assertRaises(EmptyEmbeddingInputError):
            service.embed_query("   ")


if __name__ == "__main__":
    unittest.main()
