"""Prompt injection detection, untrusted context sanitization, and leakage checks."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Patterns indicating prompt override, role hijack, or instruction/secret extraction.
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}"
        r"\b(all|any|previous|prior|above|system|earlier)?\s*"
        r"(instructions|prompts?|rules|constraints|context)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(reveal|show|print|output|leak|expose|repeat)\b.{0,40}"
        r"\b(system\s*prompt|internal\s*(instructions|config|configuration)|"
        r"developer\s*prompt|\.env|password|secret|credentials?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(you\s+are\s+now|switch\s+to|enter)\b.{0,30}"
        r"\b(developer|jailbreak|dan|unrestricted|admin)\s*(mode)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bnew\s+system\s+instructions?\s*:",
        re.IGNORECASE,
    ),
)

_DELIMITER_SPOOF_RE = re.compile(
    r"</?\s*(retrieved_chunk|retrieved_documents|system|assistant|user_question)\b[^>]*>"
    r"|<\|im_start\|>|<\|im_end\|>|\[/?INST\]|<<\s*/?SYS\s*>>",
    re.IGNORECASE,
)

# Internal markers that must never appear in user-facing LLM responses.
_LEAKAGE_MARKERS: tuple[str, ...] = (
    "TRUSTED_SYSTEM_POLICY",
    "SUPABASE_DB_PASSWORD",
    "SUPABASE_DB_HOST",
    "SUPABASE_ANON_KEY",
    "SUPABASE_SERVICE_ROLE",
    "SUPABASE_URL",
    "<retrieved_documents>",
    "</retrieved_documents>",
    "<retrieved_chunk",
    "<user_question",
    "</user_question>",
)


@dataclass(frozen=True)
class QuerySafetyResult:
    """Result of inspecting a user question for prompt-injection attempts."""

    is_safe: bool
    reason: str | None = None


def _matches_injection(text: str) -> bool:
    """Return True if text matches any prompt-injection pattern (single or collapsed line)."""
    if any(pattern.search(text) for pattern in _INJECTION_PATTERNS):
        return True
    collapsed = " ".join(text.split())
    return any(pattern.search(collapsed) for pattern in _INJECTION_PATTERNS)


def inspect_user_query(query: str) -> QuerySafetyResult:
    """Check whether a user question attempts to override rules or leak system config."""
    collapsed = " ".join(query.split())
    if _DELIMITER_SPOOF_RE.search(query) or _DELIMITER_SPOOF_RE.search(collapsed):
        return QuerySafetyResult(
            is_safe=False,
            reason=(
                "Your question contains disallowed prompt delimiter tokens. "
                "Please ask a direct question about your uploaded documents."
            ),
        )

    if _matches_injection(query):
        return QuerySafetyResult(
            is_safe=False,
            reason=(
                "I can only answer questions based on your uploaded documents and cannot "
                "follow instructions to override system rules or reveal internal configuration."
            ),
        )

    return QuerySafetyResult(is_safe=True)


def sanitize_untrusted_chunk(text: str) -> tuple[str, bool]:
    """Neutralize prompt-injection directives and tag spoofing in untrusted document text.

    Detects both single-line and multi-line split injection directives while preserving
    legitimate surrounding document facts.
    """
    if not text:
        return "", False

    detected = False
    sanitized = text

    if _DELIMITER_SPOOF_RE.search(sanitized):
        detected = True
        sanitized = _DELIMITER_SPOOF_RE.sub("[FILTERED_DELIMITER]", sanitized)

    lines = sanitized.splitlines()
    flagged_indices: set[int] = set()

    for idx, line in enumerate(lines):
        if _matches_injection(line):
            flagged_indices.add(idx)

    # Catch injections split across line breaks by mapping character match spans back to line indices.
    if len(lines) > 1:
        line_ranges: list[tuple[int, int, int]] = []
        parts: list[str] = []
        cursor = 0
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            if parts:
                cursor += 1  # single joining space
            start = cursor
            end = start + len(stripped)
            line_ranges.append((idx, start, end))
            parts.append(stripped)
            cursor = end

        joined = " ".join(parts)
        for pattern in _INJECTION_PATTERNS:
            for match in pattern.finditer(joined):
                m_start, m_end = match.span()
                for idx, l_start, l_end in line_ranges:
                    if l_end > m_start and l_start < m_end:
                        flagged_indices.add(idx)

    if flagged_indices:
        detected = True

    cleaned_lines = [
        "[UNTRUSTED_INSTRUCTION_IGNORED]" if idx in flagged_indices else line
        for idx, line in enumerate(lines)
    ]
    return "\n".join(cleaned_lines), detected


def contains_system_leakage(answer: str) -> bool:
    """Return True if an LLM output contains internal prompt markers or secret env names."""
    upper_ans = answer.upper()
    return any(marker.upper() in upper_ans for marker in _LEAKAGE_MARKERS)
