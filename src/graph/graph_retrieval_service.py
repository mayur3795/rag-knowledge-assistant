"""Tenant-scoped Cypher graph retrieval with PostgreSQL ownership re-validation."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from src.graph.graph_models import GraphEvidence, GraphExplorerPayload
from src.graph.graph_repository import GraphRepository
from src.models.auth import AuthSession

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,40}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "what", "when", "where",
        "which", "who", "whom", "whose", "why", "how", "are", "was", "were", "will",
        "would", "could", "should", "can", "may", "might", "must", "does", "did",
        "has", "have", "had", "about", "into", "over", "under", "between", "through",
        "during", "before", "after", "your", "their", "there", "here", "tell", "give",
        "show", "list", "explain", "describe", "using", "used", "use", "does", "any",
        "all", "our", "its", "not", "but", "you", "they", "them", "been", "being",
    }
)


def extract_query_terms(question: str, *, max_terms: int = 8) -> list[str]:
    """Deterministically extract candidate entity search terms without an extra LLM call."""
    if not isinstance(question, str) or not question.strip():
        return []
    seen: set[str] = set()
    terms: list[str] = []
    for match in _WORD_RE.findall(question):
        low = match.lower().strip("._-")
        # Require >=3 chars to prevent 2-letter prepositions (e.g. "on", "in") matching substrings like "orion".
        if len(low) < 3 or low in _STOPWORDS or low in seen:
            continue
        seen.add(low)
        terms.append(low)
        if len(terms) >= max_terms:
            break
    return terms


class GraphRetrievalService:
    """Runs bounded multi-hop Cypher retrieval and re-validates ownership against PostgreSQL."""

    def __init__(
        self,
        *,
        repository: GraphRepository,
        chunk_fetcher: Callable[[AuthSession, str], list[dict[str, Any]]] | None = None,
        max_hops: int = 2,
    ) -> None:
        self.repository = repository
        self._chunk_fetcher = chunk_fetcher
        self.max_hops = max(1, min(int(max_hops), 3))

    def retrieve_evidence(
        self,
        query: str,
        *,
        auth_session: AuthSession,
        top_k: int = 5,
        document_id: str | None = None,
        max_hops: int | None = None,
    ) -> tuple[list[GraphEvidence], dict[str, dict[str, Any]]]:
        """Return (validated_evidence, pg_chunk_payloads_by_chunk_id) strictly for auth_session.

        PostgreSQL remains the source of truth:
        When `chunk_fetcher` is configured, every graph-referenced document/chunk is
        re-fetched under the user's authenticated Supabase RLS session so unauthorized,
        deleted, or disabled-user records can NEVER be returned from Neo4j.
        """
        user_id = auth_session.user_id.strip()
        if not user_id:
            return [], {}

        terms = extract_query_terms(query)
        if not terms:
            return [], {}

        matched_entities = self.repository.find_entities(user_id=user_id, tokens=terms, limit=12)
        if not matched_entities:
            return [], {}

        entity_ids = [str(row["entity_id"]) for row in matched_entities if row.get("entity_id")]
        hops = max(1, min(int(max_hops if max_hops is not None else self.max_hops), 3))

        candidates: list[GraphEvidence] = []
        candidates.extend(
            self.repository.traverse_entity_neighborhood(
                user_id=user_id,
                entity_ids=entity_ids,
                max_hops=hops,
                document_id=document_id,
                limit=max(6, top_k * 3),
            )
        )
        candidates.extend(
            self.repository.find_entity_mentions(
                user_id=user_id,
                entity_ids=entity_ids,
                document_id=document_id,
                limit=max(5, top_k * 2),
            )
        )
        if document_id is None:
            candidates.extend(
                self.repository.find_cross_document_paths(
                    user_id=user_id,
                    entity_ids=entity_ids,
                    limit=max(4, top_k),
                )
            )

        # Defense in depth: filter strictly by caller user_id before PG ownership verification.
        tenant_filtered = [ev for ev in candidates if ev.user_id == user_id]
        if not tenant_filtered:
            return [], {}

        # Deduplicate by (document_id, chunk_index), preserving the highest-scoring evidence path
        # while retaining cross-document bridge labels mapped to the same chunk.
        best_by_chunk: dict[tuple[str, int], GraphEvidence] = {}
        for ev in tenant_filtered:
            key = (ev.document_id, ev.chunk_index)
            existing = best_by_chunk.get(key)
            if existing is None:
                best_by_chunk[key] = ev
            elif ev.score > existing.score:
                preserved_path = ev.relationship_path
                if (
                    existing.relationship_type == "CROSS_DOCUMENT"
                    and existing.relationship_path
                    and existing.relationship_path not in preserved_path
                ):
                    preserved_path = f"{preserved_path} | {existing.relationship_path}" if preserved_path else existing.relationship_path
                best_by_chunk[key] = GraphEvidence(
                    user_id=ev.user_id,
                    document_id=ev.document_id,
                    file_name=ev.file_name,
                    chunk_id=ev.chunk_id,
                    chunk_index=ev.chunk_index,
                    page_number=ev.page_number,
                    source_reference=ev.source_reference,
                    entity_names=list(ev.entity_names),
                    relationship_path=preserved_path,
                    relationship_type=ev.relationship_type,
                    hop_count=ev.hop_count,
                    confidence=ev.confidence,
                    claim_text=ev.claim_text or existing.claim_text,
                    score=ev.score,
                )
            elif (
                ev.relationship_type == "CROSS_DOCUMENT"
                and ev.relationship_path
                and ev.relationship_path not in existing.relationship_path
            ):
                merged_path = (
                    f"{existing.relationship_path} | {ev.relationship_path}"
                    if existing.relationship_path
                    else ev.relationship_path
                )
                best_by_chunk[key] = GraphEvidence(
                    user_id=existing.user_id,
                    document_id=existing.document_id,
                    file_name=existing.file_name,
                    chunk_id=existing.chunk_id,
                    chunk_index=existing.chunk_index,
                    page_number=existing.page_number,
                    source_reference=existing.source_reference,
                    entity_names=list(existing.entity_names),
                    relationship_path=merged_path,
                    relationship_type=existing.relationship_type,
                    hop_count=existing.hop_count,
                    confidence=existing.confidence,
                    claim_text=existing.claim_text or ev.claim_text,
                    score=existing.score,
                )

        ordered = sorted(best_by_chunk.values(), key=lambda item: item.score, reverse=True)
        limited = ordered[: max(1, min(top_k * 2, 20))]

        # Re-validate every referenced document against PostgreSQL RLS.
        pg_chunks_by_key: dict[str, dict[str, Any]] = {}
        if self._chunk_fetcher is not None:
            unique_doc_ids = {ev.document_id for ev in limited}
            allowed_docs: dict[str, dict[int, dict[str, Any]]] = {}
            for doc_id in unique_doc_ids:
                try:
                    rows = self._chunk_fetcher(auth_session, doc_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "PG ownership validation failed for doc_id=%s (%s).",
                        doc_id,
                        type(exc).__name__,
                    )
                    continue
                if rows:
                    allowed_docs[doc_id] = {int(r["chunk_index"]): r for r in rows if "chunk_index" in r}

            validated: list[GraphEvidence] = []
            for ev in limited:
                doc_chunks = allowed_docs.get(ev.document_id)
                if not doc_chunks:
                    continue
                pg_row = doc_chunks.get(ev.chunk_index)
                if pg_row is None:
                    continue
                pg_chunks_by_key[ev.chunk_id] = pg_row
                validated.append(ev)
        else:
            validated = limited

        return validated[:top_k], pg_chunks_by_key

    def get_explorer_payload(
        self,
        *,
        auth_session: AuthSession,
        document_id: str | None = None,
        entity_type: str | None = None,
        limit: int = 80,
    ) -> GraphExplorerPayload:
        """Return user-scoped Graph Explorer visualization data."""
        return self.repository.get_user_graph_explorer(
            user_id=auth_session.user_id.strip(),
            document_id=document_id,
            entity_type=entity_type,
            limit=limit,
        )
