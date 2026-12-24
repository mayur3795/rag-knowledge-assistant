"""Typed data models for local LLM integration and grounded RAG responses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

RagStatus = Literal["success", "no_context", "error"]


@dataclass(frozen=True)
class OllamaHealthStatus:
    """Health and model-availability summary for the local Ollama runtime."""

    available: bool
    base_url: str
    configured_model: str
    model_installed: bool
    installed_models: list[str] = field(default_factory=list)
    error_message: str | None = None


@dataclass(frozen=True)
class SourceCitation:
    """Validated source citation mapped strictly to a retrieved Supabase chunk."""

    citation_id: str
    document_id: str
    file_name: str
    chunk_index: int
    page_number: int | None
    page_numbers: list[int]
    similarity: float
    excerpt: str

    def format_label(self) -> str:
        """Return a human-readable document + page + chunk citation label."""
        if len(self.page_numbers) > 1:
            return f"{self.file_name} (Pages {self.page_numbers[0]}-{self.page_numbers[-1]}, Chunk {self.chunk_index})"
        if len(self.page_numbers) == 1:
            return f"{self.file_name} (Page {self.page_numbers[0]}, Chunk {self.chunk_index})"
        if self.page_number is not None:
            return f"{self.file_name} (Page {self.page_number}, Chunk {self.chunk_index})"
        return f"{self.file_name} (Chunk {self.chunk_index})"


@dataclass(frozen=True)
class RagResponse:
    """Structured end-to-end RAG answer with verified citations and latency metrics."""

    query: str
    answer: str
    citations: list[SourceCitation]
    has_sufficient_context: bool
    model_name: str
    retrieval_count: int
    status: RagStatus
    invalid_citations_filtered: list[str] = field(default_factory=list)
    prompt_injection_detected: bool = False
    retrieval_latency_ms: float = 0.0
    llm_latency_ms: float = 0.0
    total_latency_ms: float = 0.0
    error_message: str | None = None
    retrieval_mode: str = "vector"
    graph_entities: list[str] = field(default_factory=list)
    graph_paths: list[str] = field(default_factory=list)
    fallback_used: bool = False
