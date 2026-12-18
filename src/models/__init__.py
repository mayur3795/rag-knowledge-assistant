"""Domain models for document ingestion and semantic retrieval."""

from src.models.auth import AuthSession, UserProfile, UserRole
from src.models.document import (
    DocumentChunk,
    DocumentRecord,
    ExtractedDocument,
    ExtractedPage,
    IngestionResult,
)
from src.models.rag import OllamaHealthStatus, RagResponse, SourceCitation
from src.models.retrieval import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    MAX_TOP_K,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalResult,
    RetrievalValidationError,
    RetrievedChunk,
)

__all__ = [
    "AuthSession",
    "DEFAULT_SIMILARITY_THRESHOLD",
    "DEFAULT_TOP_K",
    "DocumentChunk",
    "DocumentRecord",
    "ExtractedDocument",
    "ExtractedPage",
    "IngestionResult",
    "MAX_TOP_K",
    "OllamaHealthStatus",
    "RagResponse",
    "RetrievalRequest",
    "RetrievalResponse",
    "RetrievalResult",
    "RetrievalValidationError",
    "RetrievedChunk",
    "SourceCitation",
    "UserProfile",
    "UserRole",
]
