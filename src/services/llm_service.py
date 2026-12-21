"""Configurable local Ollama LLM client with health checks and latency tracking."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import requests

from src.config import configure_stateless_http_session
from src.exceptions import (
    ConfigurationBaseError,
    LLMError,
    LLMUnavailableError,
    execute_with_retry,
    generate_correlation_id,
    is_transient_http_status,
)
from src.models.rag import OllamaHealthStatus

logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:1.5b"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 60.0
DEFAULT_OLLAMA_MAX_TOKENS = 300
DEFAULT_OLLAMA_TEMPERATURE = 0.1
DEFAULT_OLLAMA_NUM_CTX = 2048
DEFAULT_OLLAMA_KEEP_ALIVE = "5m"

DEFAULT_LLM_PROVIDER = "ollama"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-2.0-flash"
DEFAULT_CLOUD_TIMEOUT_SECONDS = 30.0
DEFAULT_CLOUD_MAX_TOKENS = 1024
SUPPORTED_LLM_PROVIDERS: frozenset[str] = frozenset({"ollama", "groq", "gemini"})


class OllamaError(LLMError):
    """Base error for local Ollama LLM operations."""


class OllamaConfigError(ConfigurationBaseError, OllamaError, ValueError):
    """Raised when Ollama configuration values are invalid."""


class OllamaUnavailableError(LLMUnavailableError, OllamaError):
    """Raised when the local Ollama service cannot be reached."""


class OllamaModelNotFoundError(OllamaError):
    """Raised when the configured Ollama model is not installed locally."""


class OllamaTimeoutError(OllamaError):
    """Raised when Ollama generation exceeds the configured timeout."""


class OllamaGenerationError(OllamaError):
    """Raised when Ollama returns an unexpected response or fails generation."""


def _parse_positive_float(raw: str, name: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise OllamaConfigError(f"Invalid {name}: must be a positive number.") from exc
    if val <= 0:
        raise OllamaConfigError(f"Invalid {name}: must be greater than 0.")
    return val


def _parse_positive_int(raw: str, name: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise OllamaConfigError(f"Invalid {name}: must be a positive integer.") from exc
    if val <= 0:
        raise OllamaConfigError(f"Invalid {name}: must be greater than 0.")
    return val


@dataclass(frozen=True)
class OllamaConfig:
    """Configuration for local CPU inference via Ollama."""

    base_url: str = DEFAULT_OLLAMA_BASE_URL
    model_name: str = DEFAULT_OLLAMA_MODEL
    timeout_seconds: float = DEFAULT_OLLAMA_TIMEOUT_SECONDS
    max_tokens: int = DEFAULT_OLLAMA_MAX_TOKENS
    temperature: float = DEFAULT_OLLAMA_TEMPERATURE
    num_ctx: int = DEFAULT_OLLAMA_NUM_CTX
    keep_alive: str = DEFAULT_OLLAMA_KEEP_ALIVE

    def __post_init__(self) -> None:
        cleaned_url = self.base_url.strip().rstrip("/")
        parsed = urlparse(cleaned_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise OllamaConfigError("OLLAMA_BASE_URL must be a valid http:// or https:// URL.")
        object.__setattr__(self, "base_url", cleaned_url)

        if not self.model_name or not self.model_name.strip():
            raise OllamaConfigError("OLLAMA_MODEL cannot be empty.")
        object.__setattr__(self, "model_name", self.model_name.strip())

        if self.timeout_seconds <= 0:
            raise OllamaConfigError("timeout_seconds must be greater than 0.")
        if self.max_tokens <= 0:
            raise OllamaConfigError("max_tokens must be greater than 0.")
        if not 0.0 <= self.temperature <= 2.0:
            raise OllamaConfigError("temperature must be between 0.0 and 2.0.")
        if self.num_ctx < 512:
            raise OllamaConfigError("num_ctx must be at least 512.")

    @classmethod
    def from_env(cls) -> OllamaConfig:
        """Build OllamaConfig from environment variables with safe local defaults."""
        base_url = os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_BASE_URL).strip() or DEFAULT_OLLAMA_BASE_URL
        model_name = os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL).strip() or DEFAULT_OLLAMA_MODEL

        raw_timeout = os.getenv("OLLAMA_TIMEOUT_SECONDS", "").strip()
        timeout_seconds = (
            _parse_positive_float(raw_timeout, "OLLAMA_TIMEOUT_SECONDS")
            if raw_timeout
            else DEFAULT_OLLAMA_TIMEOUT_SECONDS
        )

        raw_max_tok = os.getenv("OLLAMA_MAX_TOKENS", "").strip()
        max_tokens = (
            _parse_positive_int(raw_max_tok, "OLLAMA_MAX_TOKENS")
            if raw_max_tok
            else DEFAULT_OLLAMA_MAX_TOKENS
        )

        raw_temp = os.getenv("OLLAMA_TEMPERATURE", "").strip()
        if raw_temp:
            try:
                temperature = float(raw_temp)
            except ValueError as exc:
                raise OllamaConfigError("Invalid OLLAMA_TEMPERATURE: must be a float.") from exc
        else:
            temperature = DEFAULT_OLLAMA_TEMPERATURE

        raw_ctx = os.getenv("OLLAMA_NUM_CTX", "").strip()
        num_ctx = (
            _parse_positive_int(raw_ctx, "OLLAMA_NUM_CTX")
            if raw_ctx
            else DEFAULT_OLLAMA_NUM_CTX
        )

        keep_alive = os.getenv("OLLAMA_KEEP_ALIVE", DEFAULT_OLLAMA_KEEP_ALIVE).strip() or DEFAULT_OLLAMA_KEEP_ALIVE

        return cls(
            base_url=base_url,
            model_name=model_name,
            timeout_seconds=timeout_seconds,
            max_tokens=max_tokens,
            temperature=temperature,
            num_ctx=num_ctx,
            keep_alive=keep_alive,
        )


def _model_matches(installed_name: str, configured_name: str) -> bool:
    """Match Ollama model tags, handling implicit `:latest` suffix."""
    inst = installed_name.strip().lower()
    conf = configured_name.strip().lower()
    if inst == conf:
        return True
    if ":" not in conf and inst == f"{conf}:latest":
        return True
    if ":" not in inst and f"{inst}:latest" == conf:
        return True
    return False


class OllamaService:
    """Local LLM inference client talking exclusively to the local Ollama HTTP API."""

    def __init__(
        self,
        config: OllamaConfig | None = None,
        *,
        http_session: requests.Session | None = None,
    ) -> None:
        self.config = config or OllamaConfig.from_env()
        self._session = configure_stateless_http_session(http_session or requests.Session())

    def list_models(self) -> list[str]:
        """Return installed model names from Ollama `/api/tags` with bounded retry."""
        cid = generate_correlation_id()
        url = f"{self.config.base_url}/api/tags"
        probe_timeout = min(5.0, self.config.timeout_seconds)

        def _probe() -> requests.Response:
            return self._session.get(url, timeout=probe_timeout)

        try:
            resp = execute_with_retry(
                "ollama_list_models",
                _probe,
                idempotent=True,
                should_retry_result=lambda r: is_transient_http_status(r.status_code),
            )
        except requests.Timeout as exc:
            logger.warning("Ollama /api/tags timed out [cid=%s].", cid)
            raise OllamaTimeoutError(
                f"Timed out checking Ollama service at {self.config.base_url}.",
                operation="ollama_list_models",
                correlation_id=cid,
                retryable=True,
            ) from exc
        except requests.RequestException as exc:
            logger.warning("Ollama /api/tags unreachable [cid=%s type=%s].", cid, type(exc).__name__)
            raise OllamaUnavailableError(
                f"Ollama service is unavailable at {self.config.base_url}. "
                "Please install and start Ollama (`ollama serve`).",
                operation="ollama_list_models",
                correlation_id=cid,
                retryable=True,
            ) from exc

        if resp.status_code >= 400:
            raise OllamaGenerationError(
                f"Ollama health endpoint returned HTTP {resp.status_code}.",
                operation="ollama_list_models",
                correlation_id=cid,
                http_status=resp.status_code,
            )

        try:
            payload: dict[str, Any] = resp.json()
        except ValueError as exc:
            raise OllamaGenerationError(
                "Invalid JSON received from Ollama /api/tags.",
                operation="ollama_list_models",
                correlation_id=cid,
            ) from exc

        if not isinstance(payload, dict):
            raise OllamaGenerationError(
                "Unexpected response format from Ollama /api/tags.",
                operation="ollama_list_models",
                correlation_id=cid,
            )

        models = payload.get("models") or []
        names: list[str] = []
        for entry in models:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                names.append(entry["name"])
        return names

    def check_health(self) -> OllamaHealthStatus:
        """Check whether Ollama is reachable and whether the configured model is pulled."""
        try:
            installed = self.list_models()
        except OllamaError as exc:
            return OllamaHealthStatus(
                available=False,
                base_url=self.config.base_url,
                configured_model=self.config.model_name,
                model_installed=False,
                installed_models=[],
                error_message=str(exc),
            )

        model_installed = any(
            _model_matches(name, self.config.model_name) for name in installed
        )
        error_msg = None
        if not model_installed:
            error_msg = (
                f"Model '{self.config.model_name}' is not installed in Ollama. "
                f"Run `ollama pull {self.config.model_name}`."
            )

        return OllamaHealthStatus(
            available=True,
            base_url=self.config.base_url,
            configured_model=self.config.model_name,
            model_installed=model_installed,
            installed_models=installed,
            error_message=error_msg,
        )

    def generate_chat(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, float]:
        """Generate a grounded completion via Ollama `/api/chat` and return `(text, latency_ms)`."""
        url = f"{self.config.base_url}/api/chat"
        payload = {
            "model": self.config.model_name,
            "stream": False,
            "keep_alive": self.config.keep_alive,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "temperature": self.config.temperature,
                "num_predict": self.config.max_tokens,
                "num_ctx": self.config.num_ctx,
            },
        }

        cid = generate_correlation_id()
        started = time.perf_counter()
        try:
            resp = self._session.post(
                url,
                json=payload,
                timeout=self.config.timeout_seconds,
            )
        except requests.Timeout as exc:
            logger.warning(
                "Ollama /api/chat timed out after %.1fs [cid=%s model=%s].",
                self.config.timeout_seconds,
                cid,
                self.config.model_name,
            )
            raise OllamaTimeoutError(
                f"Ollama generation timed out after {self.config.timeout_seconds:.0f}s. "
                "Try a smaller prompt or ensure competing heavy models are stopped.",
                operation="ollama_generate_chat",
                correlation_id=cid,
                retryable=True,
            ) from exc
        except requests.RequestException as exc:
            logger.warning(
                "Ollama /api/chat unreachable [cid=%s type=%s].",
                cid,
                type(exc).__name__,
            )
            raise OllamaUnavailableError(
                f"Cannot connect to Ollama at {self.config.base_url}. "
                "Ensure Ollama is installed and running (`ollama serve`).",
                operation="ollama_generate_chat",
                correlation_id=cid,
                retryable=True,
            ) from exc

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        if resp.status_code == 404:
            raise OllamaModelNotFoundError(
                f"Ollama model '{self.config.model_name}' is not installed. "
                f"Run `ollama pull {self.config.model_name}`.",
                operation="ollama_generate_chat",
                correlation_id=cid,
                http_status=404,
            )

        if resp.status_code >= 400:
            error_detail = ""
            try:
                err_json = resp.json()
                if isinstance(err_json, dict) and isinstance(err_json.get("error"), str):
                    error_detail = err_json["error"]
            except ValueError:
                error_detail = ""

            lowered_err = error_detail.lower()
            logger.warning(
                "Ollama /api/chat HTTP error [cid=%s http=%s model=%s].",
                cid,
                resp.status_code,
                self.config.model_name,
            )
            if "not found" in lowered_err:
                raise OllamaModelNotFoundError(
                    f"Ollama model '{self.config.model_name}' is not installed. "
                    f"Run `ollama pull {self.config.model_name}`.",
                    operation="ollama_generate_chat",
                    correlation_id=cid,
                    http_status=resp.status_code,
                )
            if any(term in lowered_err for term in ("memory", "allocate", "oom")):
                raise OllamaGenerationError(
                    f"Local LLM ran out of memory while loading '{self.config.model_name}'. "
                    "Close memory-heavy applications and try again.",
                    operation="ollama_generate_chat",
                    correlation_id=cid,
                    http_status=resp.status_code,
                )
            raise OllamaGenerationError(
                f"Ollama generation failed with HTTP {resp.status_code}.",
                operation="ollama_generate_chat",
                correlation_id=cid,
                http_status=resp.status_code,
            )

        try:
            data = resp.json()
        except ValueError as exc:
            logger.warning("Invalid JSON from Ollama /api/chat [cid=%s].", cid)
            raise OllamaGenerationError(
                "Invalid JSON received from Ollama /api/chat.",
                operation="ollama_generate_chat",
                correlation_id=cid,
            ) from exc

        if not isinstance(data, dict):
            raise OllamaGenerationError(
                "Unexpected response payload from Ollama /api/chat.",
                operation="ollama_generate_chat",
                correlation_id=cid,
            )

        if isinstance(data.get("error"), str) and data["error"].strip():
            logger.warning("Ollama /api/chat payload error [cid=%s].", cid)
            raise OllamaGenerationError(
                "Local LLM reported a generation error. Check Ollama logs and try again.",
                operation="ollama_generate_chat",
                correlation_id=cid,
            )

        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OllamaGenerationError(
                "Ollama returned an empty response.",
                operation="ollama_generate_chat",
                correlation_id=cid,
            )

        logger.info(
            "Ollama generated response [cid=%s model=%s latency_ms=%.1f].",
            cid,
            self.config.model_name,
            latency_ms,
        )
        return content.strip(), latency_ms


@dataclass(frozen=True)
class CloudLLMConfig:
    """Configuration for optional free-tier hosted LLM APIs (Groq / Gemini)."""

    provider: str
    base_url: str
    model_name: str
    api_key: str = field(repr=False)
    timeout_seconds: float = DEFAULT_CLOUD_TIMEOUT_SECONDS
    max_tokens: int = DEFAULT_CLOUD_MAX_TOKENS
    temperature: float = DEFAULT_OLLAMA_TEMPERATURE

    def __str__(self) -> str:
        return (
            f"CloudLLMConfig(provider={self.provider!r}, model_name={self.model_name!r}, "
            f"api_key='***', timeout_seconds={self.timeout_seconds})"
        )

    def __post_init__(self) -> None:
        if self.provider not in {"groq", "gemini"}:
            raise OllamaConfigError(f"Unsupported cloud LLM provider: {self.provider!r}.")
        cleaned_url = self.base_url.strip().rstrip("/")
        parsed = urlparse(cleaned_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise OllamaConfigError(f"{self.provider.upper()} base URL must be a valid https:// URL.")
        object.__setattr__(self, "base_url", cleaned_url)
        if not self.model_name or not self.model_name.strip():
            raise OllamaConfigError(f"{self.provider.upper()}_MODEL cannot be empty.")
        object.__setattr__(self, "model_name", self.model_name.strip())
        if not self.api_key or not self.api_key.strip():
            raise OllamaConfigError(
                f"{self.provider.upper()}_API_KEY is required when LLM_PROVIDER={self.provider}."
            )
        if self.timeout_seconds <= 0:
            raise OllamaConfigError("timeout_seconds must be greater than 0.")
        if self.max_tokens <= 0:
            raise OllamaConfigError("max_tokens must be greater than 0.")
        if not 0.0 <= self.temperature <= 2.0:
            raise OllamaConfigError("temperature must be between 0.0 and 2.0.")

    @classmethod
    def from_env(cls, provider: str) -> CloudLLMConfig:
        p = provider.strip().lower()
        if p == "groq":
            default_url, default_model = DEFAULT_GROQ_BASE_URL, DEFAULT_GROQ_MODEL
        elif p == "gemini":
            default_url, default_model = DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL
        else:
            raise OllamaConfigError(f"Unsupported cloud LLM provider: {provider!r}.")

        prefix = p.upper()
        api_key = os.getenv(f"{prefix}_API_KEY", "").strip()
        model_name = os.getenv(f"{prefix}_MODEL", default_model).strip() or default_model
        raw_timeout = os.getenv(f"{prefix}_TIMEOUT_SECONDS", "").strip()
        timeout_seconds = (
            _parse_positive_float(raw_timeout, f"{prefix}_TIMEOUT_SECONDS")
            if raw_timeout
            else DEFAULT_CLOUD_TIMEOUT_SECONDS
        )
        raw_max_tok = os.getenv(f"{prefix}_MAX_TOKENS", "").strip()
        max_tokens = (
            _parse_positive_int(raw_max_tok, f"{prefix}_MAX_TOKENS")
            if raw_max_tok
            else DEFAULT_CLOUD_MAX_TOKENS
        )
        raw_temp = os.getenv(f"{prefix}_TEMPERATURE", "").strip()
        if raw_temp:
            try:
                temperature = float(raw_temp)
            except ValueError as exc:
                raise OllamaConfigError(f"Invalid {prefix}_TEMPERATURE: must be a float.") from exc
        else:
            temperature = DEFAULT_OLLAMA_TEMPERATURE
        return cls(
            provider=p,
            base_url=default_url,
            model_name=model_name,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
            max_tokens=max_tokens,
            temperature=temperature,
        )


class GroqService:
    """Optional free-tier Groq OpenAI-compatible chat client for cloud demos."""

    provider_name = "groq"

    def __init__(
        self,
        config: CloudLLMConfig | None = None,
        *,
        http_session: requests.Session | None = None,
    ) -> None:
        self.config = config or CloudLLMConfig.from_env("groq")
        self._session = configure_stateless_http_session(http_session or requests.Session())

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def check_health(self) -> OllamaHealthStatus:
        """Verify Groq API reachability and configured model availability."""
        try:
            resp = self._session.get(
                f"{self.config.base_url}/models",
                headers=self._headers(),
                timeout=min(10.0, self.config.timeout_seconds),
            )
        except requests.RequestException:
            return OllamaHealthStatus(
                available=False,
                base_url=self.config.base_url,
                configured_model=self.config.model_name,
                model_installed=False,
                error_message="Cannot reach Groq API. Check network connectivity and GROQ_API_KEY.",
            )
        if resp.status_code >= 400:
            return OllamaHealthStatus(
                available=False,
                base_url=self.config.base_url,
                configured_model=self.config.model_name,
                model_installed=False,
                error_message=f"Groq API rejected health check (HTTP {resp.status_code}).",
            )
        try:
            data = resp.json()
            items = data.get("data", []) if isinstance(data, dict) else []
            installed = [str(m.get("id", "")) for m in items if isinstance(m, dict)]
        except ValueError:
            installed = []
        found = (self.config.model_name in installed) if installed else True
        return OllamaHealthStatus(
            available=True,
            base_url=self.config.base_url,
            configured_model=self.config.model_name,
            model_installed=found,
            installed_models=installed[:25],
            error_message=None if found else f"Groq model '{self.config.model_name}' not found.",
        )

    def generate_chat(self, system_prompt: str, user_prompt: str) -> tuple[str, float]:
        """Execute a stateless chat completion against Groq's free-tier API."""
        if not isinstance(user_prompt, str) or not user_prompt.strip():
            raise OllamaGenerationError("User prompt cannot be empty.")
        cid = generate_correlation_id()
        is_gpt_oss = "gpt-oss" in self.config.model_name.lower()
        base_max_tokens = max(self.config.max_tokens, 1024) if is_gpt_oss else self.config.max_tokens
        payload: dict[str, Any] = {
            "model": self.config.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.config.temperature,
            "max_tokens": base_max_tokens,
        }
        if is_gpt_oss:
            # Keep internal reasoning concise so final answer content is always populated quickly.
            payload["reasoning_effort"] = "low"

        started = time.perf_counter()

        def _send(req_payload: dict[str, Any]) -> requests.Response:
            def _post() -> requests.Response:
                return self._session.post(
                    f"{self.config.base_url}/chat/completions",
                    headers=self._headers(),
                    json=req_payload,
                    timeout=self.config.timeout_seconds,
                )

            try:
                return execute_with_retry(
                    "groq_generate_chat",
                    _post,
                    idempotent=True,
                    should_retry_result=lambda r: is_transient_http_status(r.status_code),
                )
            except requests.Timeout as exc:
                logger.warning("Groq request timed out [cid=%s model=%s].", cid, self.config.model_name)
                raise OllamaTimeoutError(
                    f"Groq request timed out after {self.config.timeout_seconds:.0f}s.",
                    operation="groq_generate_chat",
                    correlation_id=cid,
                    retryable=True,
                ) from exc
            except requests.RequestException as exc:
                logger.warning("Groq API unreachable [cid=%s type=%s].", cid, type(exc).__name__)
                raise OllamaUnavailableError(
                    "Unable to reach Groq API right now. Please try again shortly.",
                    operation="groq_generate_chat",
                    correlation_id=cid,
                    retryable=True,
                ) from exc

        resp = _send(payload)
        if resp.status_code == 400 and "reasoning_effort" in payload:
            # Fallback if a Groq model variant rejects the optional reasoning_effort field.
            payload = {k: v for k, v in payload.items() if k != "reasoning_effort"}
            resp = _send(payload)

        def _parse_content(r: requests.Response) -> tuple[str, str]:
            if r.status_code == 404:
                raise OllamaModelNotFoundError(
                    f"Groq model '{self.config.model_name}' was not found.",
                    operation="groq_generate_chat",
                    correlation_id=cid,
                    http_status=404,
                )
            if r.status_code == 429:
                raise OllamaGenerationError(
                    "Groq free-tier rate limit reached. Please wait a moment and try again.",
                    operation="groq_generate_chat",
                    correlation_id=cid,
                    http_status=429,
                    retryable=True,
                )
            if r.status_code >= 400:
                raise OllamaGenerationError(
                    f"Groq generation failed with HTTP {r.status_code}.",
                    operation="groq_generate_chat",
                    correlation_id=cid,
                    http_status=r.status_code,
                )
            try:
                data = r.json()
                choice = data["choices"][0]
                finish_reason = str(choice.get("finish_reason") or "")
                raw_content = choice["message"].get("content")
                content = raw_content if isinstance(raw_content, str) else ""
                return content.strip(), finish_reason
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise OllamaGenerationError(
                    "Unexpected response payload received from Groq API.",
                    operation="groq_generate_chat",
                    correlation_id=cid,
                ) from exc

        content, finish_reason = _parse_content(resp)
        if not content:
            logger.warning(
                "Groq returned empty content [cid=%s model=%s finish_reason=%s]; retrying once with larger budget.",
                cid,
                self.config.model_name,
                finish_reason or "unknown",
            )
            retry_payload = {**payload, "max_tokens": max(int(payload["max_tokens"]) * 2, 2048)}
            resp = _send(retry_payload)
            content, finish_reason = _parse_content(resp)

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if not content:
            raise OllamaGenerationError(
                "Groq returned an empty response. Please try asking again.",
                operation="groq_generate_chat",
                correlation_id=cid,
                retryable=True,
            )
        logger.info("Groq generated response [cid=%s model=%s latency_ms=%.1f].", cid, self.config.model_name, latency_ms)
        return content, latency_ms


class GeminiService:
    """Optional free-tier Google Gemini REST client for cloud demos (header API key)."""

    provider_name = "gemini"

    def __init__(
        self,
        config: CloudLLMConfig | None = None,
        *,
        http_session: requests.Session | None = None,
    ) -> None:
        self.config = config or CloudLLMConfig.from_env("gemini")
        self._session = configure_stateless_http_session(http_session or requests.Session())

    def _headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self.config.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def check_health(self) -> OllamaHealthStatus:
        """Verify Gemini API reachability and configured model metadata."""
        try:
            resp = self._session.get(
                f"{self.config.base_url}/models/{self.config.model_name}",
                headers=self._headers(),
                timeout=min(10.0, self.config.timeout_seconds),
            )
        except requests.RequestException:
            return OllamaHealthStatus(
                available=False,
                base_url=self.config.base_url,
                configured_model=self.config.model_name,
                model_installed=False,
                error_message="Cannot reach Gemini API. Check network connectivity and GEMINI_API_KEY.",
            )
        if resp.status_code == 404:
            return OllamaHealthStatus(
                available=True,
                base_url=self.config.base_url,
                configured_model=self.config.model_name,
                model_installed=False,
                error_message=f"Gemini model '{self.config.model_name}' not found.",
            )
        if resp.status_code >= 400:
            return OllamaHealthStatus(
                available=False,
                base_url=self.config.base_url,
                configured_model=self.config.model_name,
                model_installed=False,
                error_message=f"Gemini API rejected health check (HTTP {resp.status_code}).",
            )
        return OllamaHealthStatus(
            available=True,
            base_url=self.config.base_url,
            configured_model=self.config.model_name,
            model_installed=True,
            installed_models=[self.config.model_name],
        )

    def generate_chat(self, system_prompt: str, user_prompt: str) -> tuple[str, float]:
        """Execute a stateless generation request against Gemini's REST API."""
        if not isinstance(user_prompt, str) or not user_prompt.strip():
            raise OllamaGenerationError("User prompt cannot be empty.")
        cid = generate_correlation_id()
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": self.config.temperature,
                "maxOutputTokens": self.config.max_tokens,
            },
        }
        url = f"{self.config.base_url}/models/{self.config.model_name}:generateContent"
        started = time.perf_counter()

        def _post() -> requests.Response:
            return self._session.post(
                url,
                headers=self._headers(),
                json=payload,
                timeout=self.config.timeout_seconds,
            )

        try:
            resp = execute_with_retry(
                "gemini_generate_chat",
                _post,
                idempotent=True,
                should_retry_result=lambda r: is_transient_http_status(r.status_code),
            )
        except requests.Timeout as exc:
            logger.warning("Gemini request timed out [cid=%s model=%s].", cid, self.config.model_name)
            raise OllamaTimeoutError(
                f"Gemini request timed out after {self.config.timeout_seconds:.0f}s.",
                operation="gemini_generate_chat",
                correlation_id=cid,
                retryable=True,
            ) from exc
        except requests.RequestException as exc:
            logger.warning("Gemini API unreachable [cid=%s type=%s].", cid, type(exc).__name__)
            raise OllamaUnavailableError(
                "Unable to reach Gemini API right now. Please try again shortly.",
                operation="gemini_generate_chat",
                correlation_id=cid,
                retryable=True,
            ) from exc

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if resp.status_code == 404:
            raise OllamaModelNotFoundError(
                f"Gemini model '{self.config.model_name}' was not found.",
                operation="gemini_generate_chat",
                correlation_id=cid,
                http_status=404,
            )
        if resp.status_code == 429:
            raise OllamaGenerationError(
                "Gemini free-tier rate limit reached. Please wait a moment and try again.",
                operation="gemini_generate_chat",
                correlation_id=cid,
                http_status=429,
                retryable=True,
            )
        if resp.status_code >= 400:
            raise OllamaGenerationError(
                f"Gemini generation failed with HTTP {resp.status_code}.",
                operation="gemini_generate_chat",
                correlation_id=cid,
                http_status=resp.status_code,
            )

        try:
            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            content = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise OllamaGenerationError(
                "Unexpected response payload received from Gemini API.",
                operation="gemini_generate_chat",
                correlation_id=cid,
            ) from exc
        if not content.strip():
            raise OllamaGenerationError(
                "Gemini returned an empty response.",
                operation="gemini_generate_chat",
                correlation_id=cid,
            )
        logger.info("Gemini generated response [cid=%s model=%s latency_ms=%.1f].", cid, self.config.model_name, latency_ms)
        return content.strip(), latency_ms


def create_llm_service(provider: str | None = None) -> OllamaService | GroqService | GeminiService:
    """Create the configured LLM service (`ollama` default, optional `groq` or `gemini`)."""
    selected = (
        provider if provider is not None else os.getenv("LLM_PROVIDER", DEFAULT_LLM_PROVIDER)
    ).strip().lower() or DEFAULT_LLM_PROVIDER
    if selected == "ollama":
        return OllamaService()
    if selected == "groq":
        return GroqService()
    if selected == "gemini":
        return GeminiService()
    allowed = ", ".join(sorted(SUPPORTED_LLM_PROVIDERS))
    raise OllamaConfigError(f"Unsupported LLM_PROVIDER {selected!r}. Expected one of: {allowed}.")
