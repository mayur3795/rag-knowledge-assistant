"""Domain models for document ingestion and semantic retrieval.

Uses PEP 562 lazy module exports so importing a submodule (e.g., `src.models.auth`)
never eagerly loads sibling model modules, preventing import-lock races during
Streamlit hot-reloads.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "AuthSession": ("src.models.auth", "AuthSession"),
    "UserProfile": ("src.models.auth", "UserProfile"),
    "UserRole": ("src.models.auth", "UserRole"),
    "DocumentChunk": ("src.models.document", "DocumentChunk"),
    "DocumentRecord": ("src.models.document", "DocumentRecord"),
    "ExtractedDocument": ("src.models.document", "ExtractedDocument"),
    "ExtractedPage": ("src.models.document", "ExtractedPage"),
    "IngestionResult": ("src.models.document", "IngestionResult"),
    "OllamaHealthStatus": ("src.models.rag", "OllamaHealthStatus"),
    "RagResponse": ("src.models.rag", "RagResponse"),
    "SourceCitation": ("src.models.rag", "SourceCitation"),
    "DEFAULT_SIMILARITY_THRESHOLD": ("src.models.retrieval", "DEFAULT_SIMILARITY_THRESHOLD"),
    "DEFAULT_TOP_K": ("src.models.retrieval", "DEFAULT_TOP_K"),
    "MAX_TOP_K": ("src.models.retrieval", "MAX_TOP_K"),
    "RetrievalRequest": ("src.models.retrieval", "RetrievalRequest"),
    "RetrievalResponse": ("src.models.retrieval", "RetrievalResponse"),
    "RetrievalResult": ("src.models.retrieval", "RetrievalResult"),
    "RetrievalValidationError": ("src.models.retrieval", "RetrievalValidationError"),
    "RetrievedChunk": ("src.models.retrieval", "RetrievedChunk"),
}

__all__ = sorted(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value
