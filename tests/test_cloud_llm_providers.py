"""Unit tests for optional free-tier Groq and Gemini LLM adapters and provider factory."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

import requests

from src.services.llm_service import (
    CloudLLMConfig,
    GeminiService,
    GroqService,
    OllamaConfigError,
    OllamaGenerationError,
    OllamaModelNotFoundError,
    OllamaService,
    OllamaTimeoutError,
    OllamaUnavailableError,
    create_llm_service,
)


def _mock_resp(status_code: int = 200, json_data: object = None) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = json_data
    return r


class TestCloudLLMProviders(unittest.TestCase):
    """Verify provider selection, secret redaction, error mapping, and health checks."""

    def test_factory_defaults_to_ollama_and_selects_cloud_providers(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsInstance(create_llm_service(), OllamaService)

        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "gsk_test_secret_123"},
            clear=True,
        ):
            svc = create_llm_service()
            self.assertIsInstance(svc, GroqService)
            self.assertEqual(svc.provider_name, "groq")
            self.assertNotIn("gsk_test_secret_123", repr(svc.config))
            self.assertNotIn("gsk_test_secret_123", str(svc.config))

        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "AIza_test_secret_456"},
            clear=True,
        ):
            svc = create_llm_service()
            self.assertIsInstance(svc, GeminiService)
            self.assertEqual(svc.provider_name, "gemini")
            self.assertNotIn("AIza_test_secret_456", repr(svc.config))
            self.assertNotIn("AIza_test_secret_456", str(svc.config))

        with patch.dict(os.environ, {"LLM_PROVIDER": "unknown"}, clear=True):
            with self.assertRaises(OllamaConfigError):
                create_llm_service()

        with patch.dict(os.environ, {"LLM_PROVIDER": "groq"}, clear=True):
            with self.assertRaises(OllamaConfigError):
                create_llm_service()

    def test_groq_generate_health_and_errors(self) -> None:
        cfg = CloudLLMConfig(
            provider="groq",
            base_url="https://api.groq.com/openai/v1",
            model_name="llama-3.1-8b-instant",
            api_key="gsk_secret",
        )
        http = MagicMock(spec=requests.Session)
        http.get.return_value = _mock_resp(200, {"data": [{"id": "llama-3.1-8b-instant"}]})
        http.post.return_value = _mock_resp(
            200,
            {"choices": [{"message": {"content": "Grounded Groq answer [S1]."}}]},
        )
        svc = GroqService(cfg, http_session=http)
        health = svc.check_health()
        self.assertTrue(health.available and health.model_installed)

        text, latency_ms = svc.generate_chat("sys", "question")
        self.assertEqual(text, "Grounded Groq answer [S1].")
        self.assertGreaterEqual(latency_ms, 0.0)
        self.assertEqual(http.post.call_args.kwargs["headers"]["Authorization"], "Bearer gsk_secret")

        http.post.return_value = _mock_resp(429, {})
        with self.assertRaises(OllamaGenerationError):
            svc.generate_chat("sys", "question")

        http.post.return_value = _mock_resp(404, {})
        with self.assertRaises(OllamaModelNotFoundError):
            svc.generate_chat("sys", "question")

        http.post.side_effect = requests.Timeout("timed out")
        with self.assertRaises(OllamaTimeoutError):
            svc.generate_chat("sys", "question")

        http.post.side_effect = requests.ConnectionError("offline")
        with self.assertRaises(OllamaUnavailableError):
            svc.generate_chat("sys", "question")

    def test_groq_gpt_oss_sets_reasoning_effort_and_retries_empty_content(self) -> None:
        cfg = CloudLLMConfig(
            provider="groq",
            base_url="https://api.groq.com/openai/v1",
            model_name="openai/gpt-oss-20b",
            api_key="gsk_secret",
        )
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_resp(200, {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}),
            _mock_resp(
                200,
                {"choices": [{"finish_reason": "stop", "message": {"content": "Recovered answer [S1]."}}]},
            ),
        ]
        svc = GroqService(cfg, http_session=http)
        text, _ = svc.generate_chat("sys", "question")
        self.assertEqual(text, "Recovered answer [S1].")
        self.assertEqual(http.post.call_count, 2)
        first_body = http.post.call_args_list[0].kwargs["json"]
        retry_body = http.post.call_args_list[1].kwargs["json"]
        self.assertEqual(first_body["reasoning_effort"], "low")
        self.assertGreaterEqual(first_body["max_tokens"], 1024)
        self.assertGreaterEqual(retry_body["max_tokens"], 2048)

    def test_gemini_uses_header_api_key_and_handles_errors(self) -> None:
        cfg = CloudLLMConfig(
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model_name="gemini-2.0-flash",
            api_key="gem_secret",
        )
        http = MagicMock(spec=requests.Session)
        http.get.return_value = _mock_resp(200, {"name": "models/gemini-2.0-flash"})
        http.post.return_value = _mock_resp(
            200,
            {"candidates": [{"content": {"parts": [{"text": "Grounded Gemini answer [S1]."}]}}]},
        )
        svc = GeminiService(cfg, http_session=http)
        health = svc.check_health()
        self.assertTrue(health.available and health.model_installed)

        text, _ = svc.generate_chat("sys", "question")
        self.assertEqual(text, "Grounded Gemini answer [S1].")
        call_url = http.post.call_args.args[0]
        call_headers = http.post.call_args.kwargs["headers"]
        self.assertNotIn("gem_secret", call_url)
        self.assertEqual(call_headers["x-goog-api-key"], "gem_secret")

        http.post.return_value = _mock_resp(200, {"candidates": [{"content": {"parts": []}}]})
        with self.assertRaises(OllamaGenerationError):
            svc.generate_chat("sys", "question")


if __name__ == "__main__":
    unittest.main()
