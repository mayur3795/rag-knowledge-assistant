"""Stage 9.5 tests for structured logging, secret redaction, metrics, and health checks."""

from __future__ import annotations

import logging
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.models.rag import OllamaHealthStatus
from src.observability import (
    OperationalMetrics,
    SensitiveDataFilter,
    StructuredLogFormatter,
    collect_system_health,
    configure_logging,
    redact_sensitive_text,
    sanitize_log_value,
)


class TestObservability(unittest.TestCase):
    """Positive and negative Stage 9.5 tests for redaction, formatting, metrics, and health."""

    def test_sensitive_data_redaction_and_log_injection_sanitization(self) -> None:
        raw = (
            "Auth header Bearer super.secret.jwt password=mySecret123 "
            "apikey=anonKey999 eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig\r\nFakeLogEntry"
        )
        redacted = redact_sensitive_text(raw)
        self.assertNotIn("mySecret123", redacted)
        self.assertNotIn("anonKey999", redacted)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", redacted)
        self.assertIn("[REDACTED]", redacted)
        self.assertIn("[REDACTED_JWT]", redacted)

        safe_val = sanitize_log_value("report.pdf\r\nInjected=Line password=abc", max_len=60)
        self.assertNotIn("\n", safe_val)
        self.assertNotIn("\r", safe_val)
        self.assertNotIn("abc", safe_val)

        filt = SensitiveDataFilter()
        record = logging.LogRecord(
            name="test.logger",
            level=logging.WARNING,
            pathname=__file__,
            lineno=10,
            msg="Failed token Bearer abcdef password=%s\nInjected",
            args=("hunter2",),
            exc_info=None,
        )
        self.assertTrue(filt.filter(record))
        formatted = StructuredLogFormatter().format(record)
        self.assertNotIn("hunter2", formatted)
        self.assertNotIn("abcdef", formatted)
        self.assertNotIn("\n", formatted)

    def test_configure_logging_is_idempotent_without_duplicate_handlers(self) -> None:
        root = logging.getLogger()
        before_ours = sum(1 for h in root.handlers if getattr(h, "_mini_rag_handler", False))
        configure_logging("INFO", force=True)
        configure_logging("DEBUG")
        after_ours = sum(1 for h in root.handlers if getattr(h, "_mini_rag_handler", False))
        self.assertEqual(after_ours, max(1, before_ours))

    def test_operational_metrics_tracks_counts_and_stage_timings(self) -> None:
        metrics = OperationalMetrics(max_samples=10)
        metrics.increment("uploads_total")
        metrics.increment("no_context_total", 2)
        metrics.record_timing("extraction", 12.5)
        metrics.record_timing("extraction", 17.5)
        snap = metrics.snapshot()

        self.assertEqual(snap["counters"]["uploads_total"], 1)
        self.assertEqual(snap["counters"]["no_context_total"], 2)
        self.assertEqual(snap["timings_ms"]["extraction"]["count"], 2)
        self.assertEqual(snap["timings_ms"]["extraction"]["last_ms"], 17.5)
        self.assertEqual(snap["timings_ms"]["extraction"]["avg_ms"], 15.0)

    def test_collect_system_health_healthy_and_degraded(self) -> None:
        mock_llm = MagicMock()
        mock_llm.check_health.return_value = OllamaHealthStatus(
            available=True,
            base_url="http://localhost:11434",
            configured_model="qwen2.5:1.5b",
            model_installed=True,
            installed_models=["qwen2.5:1.5b"],
        )
        mock_emb = MagicMock()
        mock_emb._model = object()
        mock_emb.config.model_name = "sentence-transformers/all-MiniLM-L6-v2"
        mock_emb.config.cache_dir = Path(".")

        fake_auth_cfg = MagicMock(
            supabase_url="https://example.supabase.co",
            anon_key="public-placeholder",
            timeout_seconds=5.0,
        )
        fake_resp = MagicMock(status_code=200)
        with (
            patch("src.observability.load_supabase_auth_config", return_value=fake_auth_cfg),
            patch("requests.get", return_value=fake_resp),
        ):
            report = collect_system_health(
                llm_service=mock_llm,
                embedding_service=mock_emb,
                check_supabase_auth=True,
                check_db_tcp=False,
            )
        self.assertTrue(report.overall_healthy)
        names = {c.name: c.healthy for c in report.components}
        self.assertTrue(names["streamlit"])
        self.assertTrue(names["embeddings"])
        self.assertTrue(names["supabase_auth"])
        self.assertTrue(names["ollama"])

        # Degraded Ollama state
        mock_llm.check_health.return_value = OllamaHealthStatus(
            available=False,
            base_url="http://localhost:11434",
            configured_model="qwen2.5:1.5b",
            model_installed=False,
        )
        with (
            patch("src.observability.load_supabase_auth_config", return_value=fake_auth_cfg),
            patch("requests.get", side_effect=RuntimeError("network down")),
        ):
            degraded = collect_system_health(
                llm_service=mock_llm,
                embedding_service=mock_emb,
                check_supabase_auth=True,
                check_db_tcp=False,
            )
        self.assertFalse(degraded.overall_healthy)


if __name__ == "__main__":
    unittest.main()
