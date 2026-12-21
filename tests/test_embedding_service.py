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

    def test_query_embedding_lru_cache_hit_eviction_and_immutability(self) -> None:
        call_count = 0

        def _counting_model() -> MagicMock:
            nonlocal call_count
            m = MagicMock()
            m.get_embedding_dimension.return_value = 384
            m.get_sentence_embedding_dimension.return_value = 384

            def _encode(texts, **_kwargs):
                nonlocal call_count
                call_count += len(texts)
                # Return distinct values per text so we verify exact cache mapping
                return np.array(
                    [[float(len(t)) / 100.0] + [0.01] * 383 for t in texts],
                    dtype=np.float32,
                )

            m.encode.side_effect = _encode
            return m

        model = _counting_model()
        service = EmbeddingService(
            EmbeddingConfig(query_cache_size=2),
            model_loader=lambda *_: model,
        )

        v1 = service.embed_query("alpha")
        v1_repeat = service.embed_query("  alpha  ")
        self.assertEqual(call_count, 1)
        self.assertEqual(v1, v1_repeat)

        # Mutating returned list must not corrupt cached vector
        v1[0] = 999.0
        v1_again = service.embed_query("alpha")
        self.assertNotAlmostEqual(v1_again[0], 999.0, places=3)
        self.assertAlmostEqual(v1_again[0], 0.05, places=5)

        # Capacity=2 LRU eviction: add beta, gamma -> alpha (actually beta if alpha was just touched!) evicted
        service.embed_query("beta")
        service.embed_query("alpha")  # alpha becomes MRU; beta is LRU
        service.embed_query("gamma")  # evicts beta
        self.assertEqual(call_count, 3)

        info = service.get_query_cache_info()
        self.assertEqual(info["size"], 2)
        self.assertEqual(info["maxsize"], 2)
        self.assertEqual(info["hits"], 3)
        self.assertEqual(info["misses"], 3)

        # alpha still cached, beta recomputed
        service.embed_query("alpha")
        self.assertEqual(call_count, 3)
        service.embed_query("beta")
        self.assertEqual(call_count, 4)

        # Document batch embeddings must NOT populate or evict the query cache
        service.embed_texts(["doc chunk one", "doc chunk two"])
        self.assertEqual(service.get_query_cache_info()["size"], 2)

        # Failures must never be cached
        model.encode.side_effect = RuntimeError("transient failure")
        with self.assertRaises(EmbeddingError):
            service.embed_query("fail_query")
        self.assertEqual(service.get_query_cache_info()["size"], 2)

        service.clear_query_cache()
        self.assertEqual(service.get_query_cache_info(), {"hits": 0, "misses": 0, "size": 0, "maxsize": 2})

    def test_query_embedding_cache_model_key_and_concurrency(self) -> None:
        import concurrent.futures

        model = _fake_model(dim=384, vector_value=0.07)
        service = EmbeddingService(
            EmbeddingConfig(query_cache_size=16),
            model_loader=lambda *_: model,
        )

        # Key changes when model_name or normalize_embeddings changes
        k1 = service._query_cache_key("hello")
        service.config = EmbeddingConfig(model_name="other-model", query_cache_size=16)
        k2 = service._query_cache_key("hello")
        service.config = EmbeddingConfig(normalize_embeddings=False, query_cache_size=16)
        k3 = service._query_cache_key("hello")
        self.assertNotEqual(k1, k2)
        self.assertNotEqual(k1, k3)

        service.config = EmbeddingConfig(query_cache_size=16)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: service.embed_query(f"q-{i % 4}"), range(40)))
        self.assertEqual(len(results), 40)
        self.assertTrue(all(len(v) == 384 for v in results))
        self.assertLessEqual(service.get_query_cache_info()["size"], 4)

        # Cache disabled mode
        disabled = EmbeddingService(
            EmbeddingConfig(query_cache_size=0),
            model_loader=lambda *_: _fake_model(dim=384, vector_value=0.02),
        )
        disabled.embed_query("same")
        disabled.embed_query("same")
        self.assertEqual(disabled.get_query_cache_info()["size"], 0)


if __name__ == "__main__":
    unittest.main()
