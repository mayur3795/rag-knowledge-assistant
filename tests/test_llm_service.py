"""Unit tests for the local Ollama LLM client."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

import requests

from src.services.llm_service import (
    OllamaConfig,
    OllamaConfigError,
    OllamaGenerationError,
    OllamaModelNotFoundError,
    OllamaService,
    OllamaTimeoutError,
    OllamaUnavailableError,
)


def _mock_response(status_code: int = 200, json_data: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    if json_data is None:
        resp.json.side_effect = ValueError("No JSON")
    else:
        resp.json.return_value = json_data
    return resp


class TestOllamaService(unittest.TestCase):
    """Positive and negative tests for `OllamaService` and `OllamaConfig`."""

    def test_config_validation_and_from_env(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OLLAMA_BASE_URL": "http://localhost:11434/",
                "OLLAMA_MODEL": "qwen2.5:1.5b",
                "OLLAMA_TIMEOUT_SECONDS": "45",
                "OLLAMA_MAX_TOKENS": "256",
                "OLLAMA_TEMPERATURE": "0.2",
                "OLLAMA_NUM_CTX": "2048",
            },
            clear=True,
        ):
            cfg = OllamaConfig.from_env()

        self.assertEqual(cfg.base_url, "http://localhost:11434")
        self.assertEqual(cfg.model_name, "qwen2.5:1.5b")
        self.assertEqual(cfg.timeout_seconds, 45.0)
        self.assertEqual(cfg.max_tokens, 256)

        with self.assertRaises(OllamaConfigError):
            OllamaConfig(base_url="not-a-url")
        with self.assertRaises(OllamaConfigError):
            OllamaConfig(model_name="   ")
        with self.assertRaises(OllamaConfigError):
            OllamaConfig(timeout_seconds=0)
        with self.assertRaises(OllamaConfigError):
            OllamaConfig(num_ctx=128)

    def test_health_check_available_and_model_installed(self) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _mock_response(
            200,
            {"models": [{"name": "qwen2.5:1.5b"}, {"name": "llama3.2:latest"}]},
        )

        svc = OllamaService(OllamaConfig(model_name="qwen2.5:1.5b"), http_session=session)
        health = svc.check_health()

        self.assertTrue(health.available)
        self.assertTrue(health.model_installed)
        self.assertIsNone(health.error_message)

        # Implicit :latest matching
        svc_latest = OllamaService(OllamaConfig(model_name="llama3.2"), http_session=session)
        self.assertTrue(svc_latest.check_health().model_installed)

    def test_health_check_model_not_installed(self) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _mock_response(200, {"models": [{"name": "phi3:mini"}]})

        svc = OllamaService(OllamaConfig(model_name="qwen2.5:1.5b"), http_session=session)
        health = svc.check_health()

        self.assertTrue(health.available)
        self.assertFalse(health.model_installed)
        self.assertIn("ollama pull qwen2.5:1.5b", health.error_message or "")

    def test_health_check_when_ollama_unavailable(self) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.side_effect = requests.ConnectionError("Connection refused")

        svc = OllamaService(http_session=session)
        health = svc.check_health()

        self.assertFalse(health.available)
        self.assertFalse(health.model_installed)
        self.assertIn("unavailable", (health.error_message or "").lower())

    def test_generate_chat_success(self) -> None:
        session = MagicMock(spec=requests.Session)
        session.post.return_value = _mock_response(
            200,
            {"message": {"role": "assistant", "content": "  Grounded answer [S1].  "}},
        )

        svc = OllamaService(http_session=session)
        text, latency_ms = svc.generate_chat("System rules", "Question")

        self.assertEqual(text, "Grounded answer [S1].")
        self.assertGreaterEqual(latency_ms, 0.0)
        session.post.assert_called_once()

    def test_generate_chat_error_modes(self) -> None:
        session = MagicMock(spec=requests.Session)
        svc = OllamaService(http_session=session)

        session.post.return_value = _mock_response(404, {"error": "model not found"})
        with self.assertRaises(OllamaModelNotFoundError):
            svc.generate_chat("sys", "user")

        session.post.return_value = _mock_response(200, {"message": {"content": "   "}})
        with self.assertRaises(OllamaGenerationError):
            svc.generate_chat("sys", "user")

        session.post.side_effect = requests.Timeout("timed out")
        with self.assertRaises(OllamaTimeoutError):
            svc.generate_chat("sys", "user")

        session.post.side_effect = requests.ConnectionError("refused")
        with self.assertRaises(OllamaUnavailableError):
            svc.generate_chat("sys", "user")


if __name__ == "__main__":
    unittest.main()
