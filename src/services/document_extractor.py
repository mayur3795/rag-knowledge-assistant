"""Secure document validation and text extraction for PDF and TXT files."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath, PureWindowsPath

import pymupdf

from src.config import (
    MAX_FILENAME_LENGTH,
    load_resource_limits_config,
)
from src.exceptions import DocumentError, DocumentProcessingError, DocumentTooLargeError, ValidationError
from src.models.document import ExtractedDocument, ExtractedPage, FileType

DEFAULT_MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({"pdf", "txt"})
_BLOCKED_BINARY_PREFIXES: tuple[bytes, ...] = (
    b"MZ",            # Windows PE / EXE / DLL
    b"\x7fELF",       # Linux ELF binary
    b"PK\x03\x04",    # ZIP / DOCX / JAR / APK
    b"PK\x05\x06",    # Empty ZIP
    b"\xca\xfe\xba\xbe",  # Mach-O / Java class
    b"\xcf\xfa\xed\xfe",  # Mach-O 64-bit
    b"\xfe\xed\xfa\xce",  # Mach-O 32-bit
    b"\xfe\xed\xfa\xcf",  # Mach-O 64-bit BE
    b"Rar!",          # RAR archive
    b"\x1f\x8b",      # GZIP archive
    b"7z\xbc\xaf",    # 7-Zip archive
)


class DocumentValidationError(DocumentError, ValidationError):
    """Base error for invalid uploaded documents."""


class UnsupportedFileTypeError(DocumentValidationError):
    """Raised when an uploaded file has an unsupported extension or signature."""


class EmptyDocumentError(DocumentValidationError):
    """Raised when an uploaded file is empty (0 bytes)."""


class FileTooLargeError(DocumentTooLargeError, DocumentValidationError):
    """Raised when an uploaded file exceeds the configured maximum size."""


class CorruptedPDFError(DocumentProcessingError, DocumentValidationError):
    """Raised when a PDF cannot be parsed due to file corruption."""


class PasswordProtectedPDFError(DocumentProcessingError, DocumentValidationError):
    """Raised when an uploaded PDF requires a password to read."""


class NoExtractableTextError(DocumentProcessingError, DocumentValidationError):
    """Raised when no meaningful text can be extracted from a document."""


class InvalidTextEncodingError(DocumentProcessingError, DocumentValidationError):
    """Raised when a TXT file cannot be decoded as valid UTF-8 text."""


class DocumentResourceLimitError(DocumentProcessingError, DocumentValidationError):
    """Raised when a document exceeds configured page-count or text-size safety limits."""


def get_max_pdf_pages() -> int:
    """Read validated max PDF pages from centralized resource limits (default 200)."""
    return load_resource_limits_config(load_env=False).max_pdf_pages


def get_max_extracted_text_chars() -> int:
    """Read validated extracted text limit from centralized limits (default 500,000)."""
    return load_resource_limits_config(load_env=False).max_extracted_text_chars


def sanitize_filename(file_name: str) -> str:
    """Extract a safe basename and reject path traversal, markup chars, or invalid names."""
    if not file_name or "\x00" in file_name:
        raise DocumentValidationError("Invalid file name.")

    # Strip both Windows and POSIX directory paths regardless of host OS.
    win_name = PureWindowsPath(file_name).name
    clean_name = PurePosixPath(win_name).name.strip()

    if not clean_name or clean_name in {".", ".."}:
        raise DocumentValidationError("Invalid file name.")

    # Strip control characters and markup/quote characters that could break XML/HTML contexts.
    clean_name = re.sub(r"[\x00-\x1f\x7f<>\"']", "", clean_name).strip()
    if not clean_name or clean_name in {".", ".."}:
        raise DocumentValidationError("Invalid file name.")

    if len(clean_name) > MAX_FILENAME_LENGTH:
        suffix = Path(clean_name).suffix[:16]
        stem_budget = max(1, MAX_FILENAME_LENGTH - len(suffix))
        clean_name = clean_name[:stem_budget] + suffix

    return clean_name


def validate_file_type(file_name: str) -> FileType:
    """Validate and return the normalized file extension ('pdf' or 'txt')."""
    suffix = Path(file_name).suffix.lower().lstrip(".")
    if suffix not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFileTypeError(
            "Unsupported file type. Only PDF (.pdf) and TXT (.txt) files are supported."
        )
    return suffix  # type: ignore[return-value]


def validate_uploaded_file(
    file_name: str,
    file_bytes: bytes,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    max_txt_size_bytes: int | None = None,
) -> tuple[str, FileType]:
    """Validate filename, extension, size, and actual file magic/content signature."""
    if max_file_size_bytes <= 0:
        raise ValueError("max_file_size_bytes must be a positive integer.")

    safe_name = sanitize_filename(file_name)
    file_type = validate_file_type(safe_name)

    if not isinstance(file_bytes, (bytes, bytearray)) or len(file_bytes) == 0:
        raise EmptyDocumentError("The uploaded file is empty.")

    effective_limit = (
        min(max_file_size_bytes, max_txt_size_bytes)
        if file_type == "txt" and max_txt_size_bytes is not None
        else max_file_size_bytes
    )
    if effective_limit <= 0:
        raise ValueError("max_txt_size_bytes must be a positive integer.")

    if len(file_bytes) > effective_limit:
        if effective_limit >= 1024 * 1024:
            limit_label = f"{effective_limit / (1024 * 1024):.1f} MB"
        else:
            limit_label = f"{effective_limit} bytes"
        raise FileTooLargeError(
            f"File exceeds the maximum allowed size of {limit_label}."
        )

    header_head = bytes(file_bytes[:16])
    for sig in _BLOCKED_BINARY_PREFIXES:
        if header_head.startswith(sig):
            raise UnsupportedFileTypeError(
                "Executable, archive, or non-document binary files are not allowed."
            )

    if file_type == "pdf":
        header_window = bytes(file_bytes[:1024])
        if b"%PDF-" not in header_window:
            raise CorruptedPDFError(
                "Invalid PDF file: missing PDF header signature."
            )
    elif b"\x00" in file_bytes:
        raise InvalidTextEncodingError(
            "Invalid TXT file: binary null bytes detected."
        )

    return safe_name, file_type


def _extract_pdf_pages(
    file_bytes: bytes,
    *,
    max_pdf_pages: int | None = None,
    max_extracted_chars: int | None = None,
) -> list[ExtractedPage]:
    """Extract PDF text strictly in-memory page by page with resource safety bounds."""
    resolved_max_pages = max_pdf_pages if max_pdf_pages is not None else get_max_pdf_pages()
    resolved_max_chars = (
        max_extracted_chars
        if max_extracted_chars is not None
        else get_max_extracted_text_chars()
    )
    if resolved_max_pages <= 0:
        raise ValueError("max_pdf_pages must be a positive integer.")
    if resolved_max_chars <= 0:
        raise ValueError("max_extracted_chars must be a positive integer.")

    pages: list[ExtractedPage] = []
    total_chars = 0
    doc = None
    try:
        doc = pymupdf.open(stream=file_bytes, filetype="pdf")
        if doc.needs_pass:
            raise PasswordProtectedPDFError(
                "Password-protected PDF files are not supported. Please unlock the PDF and try again."
            )

        if len(doc) > resolved_max_pages:
            raise DocumentResourceLimitError(
                f"PDF exceeds the maximum supported limit of {resolved_max_pages} pages."
            )

        for idx in range(len(doc)):
            page = doc.load_page(idx)
            text = page.get_text("text") or ""
            if text.strip():
                total_chars += len(text)
                if total_chars > resolved_max_chars:
                    raise DocumentResourceLimitError(
                        f"Extracted document text exceeds the maximum limit of "
                        f"{resolved_max_chars:,} characters."
                    )
                pages.append(ExtractedPage(page_number=idx + 1, text=text))
    except (PasswordProtectedPDFError, DocumentResourceLimitError):
        raise
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise CorruptedPDFError(
            "Unable to parse PDF file. The file may be corrupted or malformed."
        ) from exc
    finally:
        if doc is not None:
            doc.close()

    if not pages:
        raise NoExtractableTextError(
            "No extractable text was found in the PDF (it may be scanned or blank)."
        )

    return pages


def _extract_txt_pages(
    file_bytes: bytes,
    *,
    max_extracted_chars: int | None = None,
) -> list[ExtractedPage]:
    """Decode UTF-8 / UTF-8-BOM text safely and validate non-empty bounded content."""
    resolved_max_chars = (
        max_extracted_chars
        if max_extracted_chars is not None
        else get_max_extracted_text_chars()
    )
    if resolved_max_chars <= 0:
        raise ValueError("max_extracted_chars must be a positive integer.")

    try:
        decoded = bytes(file_bytes).decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise InvalidTextEncodingError(
            "Invalid TXT encoding. Please upload a valid UTF-8 encoded text file."
        ) from exc

    if not decoded.strip():
        raise NoExtractableTextError(
            "No meaningful text was found in the uploaded TXT file."
        )

    if len(decoded) > resolved_max_chars:
        raise DocumentResourceLimitError(
            f"Extracted document text exceeds the maximum limit of "
            f"{resolved_max_chars:,} characters."
        )

    return [ExtractedPage(page_number=1, text=decoded)]


def extract_validated_document(
    safe_name: str,
    file_type: FileType,
    file_bytes: bytes,
    *,
    max_pdf_pages: int | None = None,
    max_extracted_chars: int | None = None,
) -> ExtractedDocument:
    """Extract text page-by-page from an already-validated PDF or TXT file."""
    if file_type == "pdf":
        pages = _extract_pdf_pages(
            file_bytes,
            max_pdf_pages=max_pdf_pages,
            max_extracted_chars=max_extracted_chars,
        )
    else:
        pages = _extract_txt_pages(
            file_bytes,
            max_extracted_chars=max_extracted_chars,
        )

    return ExtractedDocument(
        file_name=safe_name,
        file_type=file_type,
        file_size=len(file_bytes),
        pages=pages,
    )


def extract_document(
    file_name: str,
    file_bytes: bytes,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    max_txt_size_bytes: int | None = None,
    max_pdf_pages: int | None = None,
    max_extracted_chars: int | None = None,
) -> ExtractedDocument:
    """Validate and extract text page-by-page from an uploaded PDF or TXT file."""
    safe_name, file_type = validate_uploaded_file(
        file_name,
        file_bytes,
        max_file_size_bytes=max_file_size_bytes,
        max_txt_size_bytes=max_txt_size_bytes,
    )
    return extract_validated_document(
        safe_name,
        file_type,
        file_bytes,
        max_pdf_pages=max_pdf_pages,
        max_extracted_chars=max_extracted_chars,
    )
