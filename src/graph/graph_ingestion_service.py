"""Idempotent derived Neo4j knowledge graph ingestion pipeline (bounded sequential Ollama calls)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from src.graph.entity_extractor import OllamaEntityExtractor
from src.graph.entity_resolver import make_chunk_id, resolve_extraction_for_chunk
from src.graph.graph_config import DEFAULT_EXTRACTION_VERSION
from src.graph.graph_models import GraphIngestionSummary
from src.graph.graph_repository import GraphRepository
from src.graph.graph_schema import ensure_graph_schema

logger = logging.getLogger(__name__)


def _build_source_reference(file_name: str, page_number: int | None, chunk_index: int) -> str:
    if page_number is not None:
        return f"{file_name} (Page {page_number}, Chunk {chunk_index})"
    return f"{file_name} (Chunk {chunk_index})"


class GraphIngestionService:
    """Indexes already-persisted PostgreSQL chunks into Neo4j without risking PG durability."""

    def __init__(
        self,
        *,
        repository: GraphRepository,
        extractor: OllamaEntityExtractor,
        extraction_version: str = DEFAULT_EXTRACTION_VERSION,
        max_chunks_per_document: int = 30,
    ) -> None:
        self.repository = repository
        self.extractor = extractor
        self.extraction_version = extraction_version
        self.max_chunks_per_document = max(1, min(max_chunks_per_document, 100))
        self._schema_ready = False

    def _ensure_schema_once(self) -> None:
        if not self._schema_ready:
            ensure_graph_schema(self.repository.client)
            self._schema_ready = True

    def index_document_chunks(
        self,
        *,
        user_id: str,
        document_id: str,
        file_name: str,
        chunks: list[Any],
        document_status: str = "completed",
        created_at: str | None = None,
        resume: bool = True,
    ) -> GraphIngestionSummary:
        """Idempotently extract and persist entities/relationships/claims for one document.

        - PostgreSQL ingestion is already complete before this runs.
        - A Neo4j or Ollama failure returns status='failed'/'partial' and never raises.
        - Sequential chunk extraction prevents unbounded parallel CPU/Ollama overload.
        """
        started = time.perf_counter()
        uid = user_id.strip()
        doc_id = document_id.strip()
        if not uid or not doc_id:
            return GraphIngestionSummary(
                document_id=doc_id,
                status="skipped",
                error_message="Missing user_id or document_id.",
            )

        if not self.repository.client.config.enabled:
            return GraphIngestionSummary(
                document_id=doc_id,
                status="skipped",
                error_message="GraphRAG disabled.",
            )

        if not chunks:
            return GraphIngestionSummary(document_id=doc_id, status="skipped")

        ts = created_at or datetime.now(tz=timezone.utc).isoformat()
        bounded_chunks = list(chunks[: self.max_chunks_per_document])

        chunk_payloads = [
            {
                "chunk_id": make_chunk_id(doc_id, int(ch.chunk_index)),
                "chunk_index": int(ch.chunk_index),
                "page_number": getattr(ch, "page_number", None),
                "source_reference": _build_source_reference(
                    file_name,
                    getattr(ch, "page_number", None),
                    int(ch.chunk_index),
                ),
            }
            for ch in bounded_chunks
        ]

        try:
            self._ensure_schema_once()
            self.repository.upsert_document_and_chunks(
                user_id=uid,
                document_id=doc_id,
                file_name=file_name,
                document_status=document_status,
                created_at=ts,
                chunks=chunk_payloads,
            )
            already_indexed = (
                self.repository.get_indexed_chunk_ids(user_id=uid, document_id=doc_id)
                if resume
                else set()
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = round(time.perf_counter() - started, 3)
            logger.warning(
                "Graph ingestion unavailable [user_id=%s doc_id=%s type=%s].",
                uid,
                doc_id,
                type(exc).__name__,
            )
            return GraphIngestionSummary(
                document_id=doc_id,
                status="failed",
                duration_seconds=elapsed,
                error_message=f"Neo4j unavailable ({type(exc).__name__}).",
            )

        chunks_indexed = 0
        entities_upserted = 0
        relationships_upserted = 0
        claims_upserted = 0
        failures = 0

        # Sequential extraction respects CPU-only 16GB RAM hardware limits.
        for ch, meta in zip(bounded_chunks, chunk_payloads):
            chunk_id = meta["chunk_id"]
            if chunk_id in already_indexed:
                continue
            try:
                extraction = self.extractor.extract_from_chunk(ch.content)
                resolved_entities, resolved_rels, resolved_claims = resolve_extraction_for_chunk(
                    user_id=uid,
                    document_id=doc_id,
                    chunk_id=chunk_id,
                    extraction=extraction,
                    extraction_version=self.extraction_version,
                )
                e_cnt, r_cnt, cl_cnt = self.repository.upsert_chunk_graph(
                    user_id=uid,
                    document_id=doc_id,
                    chunk_id=chunk_id,
                    entities=resolved_entities,
                    relationships=resolved_rels,
                    claims=resolved_claims,
                    extraction_version=self.extraction_version,
                )
                chunks_indexed += 1
                entities_upserted += e_cnt
                relationships_upserted += r_cnt
                claims_upserted += cl_cnt
            except Exception as exc:  # noqa: BLE001
                failures += 1
                logger.warning(
                    "Graph chunk extraction failed [user_id=%s doc_id=%s chunk_id=%s type=%s].",
                    uid,
                    doc_id,
                    chunk_id,
                    type(exc).__name__,
                )

        elapsed = round(time.perf_counter() - started, 3)
        if failures == 0:
            status = "completed"
        elif chunks_indexed > 0:
            status = "partial"
        else:
            status = "failed"

        logger.info(
            "Graph ingestion finished [user_id=%s doc_id=%s status=%s chunks=%d entities=%d rels=%d claims=%d failures=%d duration_ms=%.1f].",
            uid,
            doc_id,
            status,
            chunks_indexed,
            entities_upserted,
            relationships_upserted,
            claims_upserted,
            failures,
            elapsed * 1000.0,
        )
        return GraphIngestionSummary(
            document_id=doc_id,
            status=status,
            chunks_indexed=chunks_indexed,
            entities_upserted=entities_upserted,
            relationships_upserted=relationships_upserted,
            claims_upserted=claims_upserted,
            extraction_failures=failures,
            duration_seconds=elapsed,
            error_message=None if failures == 0 else f"{failures} chunk(s) failed graph extraction.",
        )
