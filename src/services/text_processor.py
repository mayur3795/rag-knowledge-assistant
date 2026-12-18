"""Text cleaning and preprocessing utilities for extracted documents."""

from __future__ import annotations

import re

from src.models.document import ExtractedDocument, ExtractedPage
from src.services.document_extractor import NoExtractableTextError

# Remove non-printable ASCII control chars except newline (\n) and tab (\t).
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t]+")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")


def clean_text(text: str) -> str:
    """Normalize whitespace and line endings while preserving meaning and paragraphs."""
    if not text:
        return ""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _CONTROL_CHARS_RE.sub("", normalized)

    cleaned_lines = [
        _HORIZONTAL_SPACE_RE.sub(" ", line).strip()
        for line in normalized.split("\n")
    ]
    joined = "\n".join(cleaned_lines)
    joined = _EXCESS_NEWLINES_RE.sub("\n\n", joined)
    return joined.strip()


def clean_extracted_document(document: ExtractedDocument) -> ExtractedDocument:
    """Clean every page of an ExtractedDocument and drop pages that become empty."""
    cleaned_pages: list[ExtractedPage] = []
    for page in document.pages:
        cleaned = clean_text(page.text)
        if cleaned:
            cleaned_pages.append(
                ExtractedPage(page_number=page.page_number, text=cleaned)
            )

    if not cleaned_pages:
        raise NoExtractableTextError(
            "Document contains no meaningful text after preprocessing."
        )

    return ExtractedDocument(
        file_name=document.file_name,
        file_type=document.file_type,
        file_size=document.file_size,
        pages=cleaned_pages,
    )
