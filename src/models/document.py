"""Typed data models for the document ingestion pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal


FileType = Literal["pdf", "txt"]
IngestionStatus = Literal["uploaded", "processing", "completed", "failed"]


@dataclass(frozen=True)
class ExtractedPage:
    """Extracted text content for a single document page."""

    page_number: int
    text: str


@dataclass(frozen=True)
class ExtractedDocument:
    """Normalized representation of an extracted PDF or TXT document."""

    file_name: str
    file_type: FileType
    file_size: int
    pages: list[ExtractedPage]

    @property
    def page_count(self) -> int:
        """Return the number of non-empty extracted pages."""
        return len(self.pages)


@dataclass(frozen=True)
class DocumentChunk:
    """A single chunk ready for embedding and database persistence."""

    chunk_index: int
    content: str
    page_number: int | None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DocumentRecord:
    """Persisted document summary retrieved from `public.documents`."""

    id: str
    file_name: str
    file_type: str
    file_size: int | None
    status: str
    created_at: datetime
    chunk_count: int = 0


@dataclass(frozen=True)
class IngestionResult:
    """Structured result returned after running the ingestion pipeline."""

    document_id: str | None
    file_name: str
    file_type: str
    file_size: int
    page_count: int
    chunk_count: int
    embedding_dimension: int
    status: IngestionStatus
    duration_seconds: float
    error_message: str | None = None
    is_duplicate: bool = False
    graph_status: str | None = None
