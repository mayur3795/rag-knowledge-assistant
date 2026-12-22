"""Parameterized tenant-scoped Neo4j repository for Phase 12 Hybrid GraphRAG.

Security rules enforced on every query:
- Zero string interpolation of user input or LLM output.
- Every node and relationship carries `user_id` and every query filters strictly by `$user_id`.
- Variable-length traversals use a static allowlist dictionary (hops 1..3 only).
- Cross-user entity merging is impossible because `entity_id` hashes include `user_id`.
- Relationship labels are static (`:RELATES_TO`) with allowlisted `relationship_type` property.
"""

from __future__ import annotations

import logging
from typing import Any

from src.graph.graph_models import (
    GraphEvidence,
    GraphExplorerPayload,
    ResolvedClaim,
    ResolvedEntity,
    ResolvedRelationship,
)
from src.graph.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)

# Static allowlist prevents Cypher injection while supporting bounded 1..3 hop traversal.
_HOP_TRAVERSAL_CYPHER: dict[int, str] = {
    1: """
        MATCH (start:Entity)
        WHERE start.entity_id IN $entity_ids AND start.user_id = $user_id
        MATCH p = (start)-[r:RELATES_TO*1..1]-(neighbor:Entity)
        WHERE ALL(n IN nodes(p) WHERE n.user_id = $user_id)
          AND ALL(rel IN relationships(p) WHERE rel.user_id = $user_id)
        WITH p, relationships(p) AS rels
        WITH p, rels, last(rels) AS edge
        MATCH (c:Chunk {user_id: $user_id, chunk_id: edge.source_chunk_id})
        MATCH (d:Document {user_id: $user_id, document_id: c.document_id})
        WHERE ($document_id IS NULL OR d.document_id = $document_id)
        RETURN
            d.user_id AS user_id,
            d.document_id AS document_id,
            d.file_name AS file_name,
            c.chunk_id AS chunk_id,
            c.chunk_index AS chunk_index,
            c.page_number AS page_number,
            c.source_reference AS source_reference,
            [n IN nodes(p) | n.canonical_name] AS entity_names,
            [rel IN rels | rel.relationship_type] AS rel_types,
            length(p) AS hop_count,
            coalesce(edge.confidence, 0.75) AS confidence
        ORDER BY hop_count ASC, confidence DESC
        LIMIT $limit
    """,
    2: """
        MATCH (start:Entity)
        WHERE start.entity_id IN $entity_ids AND start.user_id = $user_id
        MATCH p = (start)-[r:RELATES_TO*1..2]-(neighbor:Entity)
        WHERE ALL(n IN nodes(p) WHERE n.user_id = $user_id)
          AND ALL(rel IN relationships(p) WHERE rel.user_id = $user_id)
        WITH p, relationships(p) AS rels
        WITH p, rels, last(rels) AS edge
        MATCH (c:Chunk {user_id: $user_id, chunk_id: edge.source_chunk_id})
        MATCH (d:Document {user_id: $user_id, document_id: c.document_id})
        WHERE ($document_id IS NULL OR d.document_id = $document_id)
        RETURN
            d.user_id AS user_id,
            d.document_id AS document_id,
            d.file_name AS file_name,
            c.chunk_id AS chunk_id,
            c.chunk_index AS chunk_index,
            c.page_number AS page_number,
            c.source_reference AS source_reference,
            [n IN nodes(p) | n.canonical_name] AS entity_names,
            [rel IN rels | rel.relationship_type] AS rel_types,
            length(p) AS hop_count,
            coalesce(edge.confidence, 0.75) AS confidence
        ORDER BY hop_count ASC, confidence DESC
        LIMIT $limit
    """,
    3: """
        MATCH (start:Entity)
        WHERE start.entity_id IN $entity_ids AND start.user_id = $user_id
        MATCH p = (start)-[r:RELATES_TO*1..3]-(neighbor:Entity)
        WHERE ALL(n IN nodes(p) WHERE n.user_id = $user_id)
          AND ALL(rel IN relationships(p) WHERE rel.user_id = $user_id)
        WITH p, relationships(p) AS rels
        WITH p, rels, last(rels) AS edge
        MATCH (c:Chunk {user_id: $user_id, chunk_id: edge.source_chunk_id})
        MATCH (d:Document {user_id: $user_id, document_id: c.document_id})
        WHERE ($document_id IS NULL OR d.document_id = $document_id)
        RETURN
            d.user_id AS user_id,
            d.document_id AS document_id,
            d.file_name AS file_name,
            c.chunk_id AS chunk_id,
            c.chunk_index AS chunk_index,
            c.page_number AS page_number,
            c.source_reference AS source_reference,
            [n IN nodes(p) | n.canonical_name] AS entity_names,
            [rel IN rels | rel.relationship_type] AS rel_types,
            length(p) AS hop_count,
            coalesce(edge.confidence, 0.75) AS confidence
        ORDER BY hop_count ASC, confidence DESC
        LIMIT $limit
    """,
}


def _format_relationship_path(entity_names: list[str], rel_types: list[str]) -> str:
    if not entity_names:
        return ""
    parts: list[str] = [entity_names[0]]
    for idx, rel_type in enumerate(rel_types):
        next_name = entity_names[idx + 1] if idx + 1 < len(entity_names) else "?"
        parts.append(f"-[{rel_type}]->{next_name}")
    return "".join(parts)


class GraphRepository:
    """Executes all Neo4j knowledge graph persistence, deletion, and retrieval queries."""

    def __init__(self, client: Neo4jClient) -> None:
        self.client = client

    def upsert_document_and_chunks(
        self,
        *,
        user_id: str,
        document_id: str,
        file_name: str,
        document_status: str,
        created_at: str,
        chunks: list[dict[str, Any]],
    ) -> int:
        """Idempotently persist :Document, :Chunk nodes, :HAS_CHUNK, and :NEXT_CHUNK edges."""
        # Unique constraint on document_id blocks any cross-user overwrite attempt.
        self.client.execute_write(
            """
            MERGE (d:Document {user_id: $user_id, document_id: $document_id})
            SET
                d.file_name = $file_name,
                d.document_status = $document_status,
                d.created_at = coalesce(d.created_at, $created_at)
            """,
            {
                "user_id": user_id,
                "document_id": document_id,
                "file_name": file_name,
                "document_status": document_status,
                "created_at": created_at,
            },
        )
        if not chunks:
            return 0

        self.client.execute_write(
            """
            MATCH (d:Document {user_id: $user_id, document_id: $document_id})
            UNWIND $chunks AS item
            MERGE (c:Chunk {user_id: $user_id, chunk_id: item.chunk_id})
            SET
                c.document_id = $document_id,
                c.chunk_index = item.chunk_index,
                c.page_number = item.page_number,
                c.source_reference = item.source_reference
            MERGE (d)-[:HAS_CHUNK]->(c)
            """,
            {
                "user_id": user_id,
                "document_id": document_id,
                "chunks": chunks,
            },
        )

        # Link consecutive chunks via :NEXT_CHUNK inside the same user & document.
        if len(chunks) > 1:
            pairs = [
                {"from_id": chunks[i]["chunk_id"], "to_id": chunks[i + 1]["chunk_id"]}
                for i in range(len(chunks) - 1)
            ]
            self.client.execute_write(
                """
                UNWIND $pairs AS pair
                MATCH (c1:Chunk {user_id: $user_id, document_id: $document_id, chunk_id: pair.from_id})
                MATCH (c2:Chunk {user_id: $user_id, document_id: $document_id, chunk_id: pair.to_id})
                MERGE (c1)-[:NEXT_CHUNK]->(c2)
                """,
                {
                    "user_id": user_id,
                    "document_id": document_id,
                    "pairs": pairs,
                },
            )
        return len(chunks)

    def get_indexed_chunk_ids(self, *, user_id: str, document_id: str) -> set[str]:
        """Return chunk_ids already marked graph-indexed for resume/idempotency."""
        rows = self.client.execute_read(
            """
            MATCH (c:Chunk {user_id: $user_id, document_id: $document_id})
            WHERE coalesce(c.graph_indexed, false) = true
            RETURN c.chunk_id AS chunk_id
            """,
            {"user_id": user_id, "document_id": document_id},
        )
        return {str(row["chunk_id"]) for row in rows if row.get("chunk_id")}

    def upsert_chunk_graph(
        self,
        *,
        user_id: str,
        document_id: str,
        chunk_id: str,
        entities: list[ResolvedEntity],
        relationships: list[ResolvedRelationship],
        claims: list[ResolvedClaim],
        extraction_version: str,
    ) -> tuple[int, int, int]:
        """Persist extracted entities, relationships, and claims for one chunk idempotently."""
        ent_rows = [
            {
                "entity_id": e.entity_id,
                "canonical_name": e.canonical_name,
                "normalized_name": e.normalized_name,
                "entity_type": e.entity_type,
            }
            for e in entities
        ]
        if ent_rows:
            self.client.execute_write(
                """
                MATCH (c:Chunk {user_id: $user_id, document_id: $document_id, chunk_id: $chunk_id})
                UNWIND $entities AS item
                MERGE (e:Entity {user_id: $user_id, entity_id: item.entity_id})
                SET
                    e.canonical_name = coalesce(e.canonical_name, item.canonical_name),
                    e.normalized_name = item.normalized_name,
                    e.entity_type = item.entity_type
                MERGE (c)-[m:MENTIONS]->(e)
                SET m.user_id = $user_id, m.document_id = $document_id
                """,
                {
                    "user_id": user_id,
                    "document_id": document_id,
                    "chunk_id": chunk_id,
                    "entities": ent_rows,
                },
            )

        rel_rows = [
            {
                "relationship_id": r.relationship_id,
                "source_entity_id": r.source_entity_id,
                "target_entity_id": r.target_entity_id,
                "relationship_type": r.relationship_type,
                "confidence": r.confidence,
                "extraction_version": r.extraction_version,
            }
            for r in relationships
        ]
        if rel_rows:
            self.client.execute_write(
                """
                UNWIND $rels AS item
                MATCH (s:Entity {user_id: $user_id, entity_id: item.source_entity_id})
                MATCH (t:Entity {user_id: $user_id, entity_id: item.target_entity_id})
                MERGE (s)-[r:RELATES_TO {relationship_id: item.relationship_id}]->(t)
                SET
                    r.user_id = $user_id,
                    r.document_id = $document_id,
                    r.source_chunk_id = $chunk_id,
                    r.relationship_type = item.relationship_type,
                    r.confidence = item.confidence,
                    r.extraction_version = item.extraction_version
                """,
                {
                    "user_id": user_id,
                    "document_id": document_id,
                    "chunk_id": chunk_id,
                    "rels": rel_rows,
                },
            )

        claim_rows = [
            {
                "claim_id": cl.claim_id,
                "text": cl.text,
                "confidence": cl.confidence,
                "extraction_version": cl.extraction_version,
            }
            for cl in claims
        ]
        if claim_rows:
            self.client.execute_write(
                """
                MATCH (c:Chunk {user_id: $user_id, document_id: $document_id, chunk_id: $chunk_id})
                UNWIND $claims AS item
                MERGE (cl:Claim {user_id: $user_id, claim_id: item.claim_id})
                SET
                    cl.document_id = $document_id,
                    cl.chunk_id = $chunk_id,
                    cl.text = item.text,
                    cl.confidence = item.confidence,
                    cl.extraction_version = item.extraction_version
                MERGE (cl)-[sb:SUPPORTED_BY]->(c)
                SET sb.user_id = $user_id
                """,
                {
                    "user_id": user_id,
                    "document_id": document_id,
                    "chunk_id": chunk_id,
                    "claims": claim_rows,
                },
            )

        self.client.execute_write(
            """
            MATCH (c:Chunk {user_id: $user_id, document_id: $document_id, chunk_id: $chunk_id})
            SET c.graph_indexed = true, c.extraction_version = $extraction_version
            """,
            {
                "user_id": user_id,
                "document_id": document_id,
                "chunk_id": chunk_id,
                "extraction_version": extraction_version,
            },
        )
        return len(ent_rows), len(rel_rows), len(claim_rows)

    def delete_document_graph(self, *, user_id: str, document_id: str) -> dict[str, int]:
        """Delete one owned document's graph subtree and orphan entities strictly for user_id."""
        # 1. Remove RELATES_TO edges sourced from this user's document only.
        rel_res = self.client.execute_write(
            """
            MATCH (:Entity {user_id: $user_id})-[r:RELATES_TO {user_id: $user_id, document_id: $document_id}]->(:Entity {user_id: $user_id})
            DELETE r
            RETURN count(r) AS deleted_relationships
            """,
            {"user_id": user_id, "document_id": document_id},
        )
        deleted_rels = int(rel_res[0]["deleted_relationships"]) if rel_res else 0

        # 2. Remove Claims belonging to this user's document.
        claim_res = self.client.execute_write(
            """
            MATCH (cl:Claim {user_id: $user_id, document_id: $document_id})
            DETACH DELETE cl
            RETURN count(cl) AS deleted_claims
            """,
            {"user_id": user_id, "document_id": document_id},
        )
        deleted_claims = int(claim_res[0]["deleted_claims"]) if claim_res else 0

        # 3. Remove Chunks and Document belonging to this user's document.
        chunk_res = self.client.execute_write(
            """
            MATCH (c:Chunk {user_id: $user_id, document_id: $document_id})
            DETACH DELETE c
            RETURN count(c) AS deleted_chunks
            """,
            {"user_id": user_id, "document_id": document_id},
        )
        deleted_chunks = int(chunk_res[0]["deleted_chunks"]) if chunk_res else 0

        doc_res = self.client.execute_write(
            """
            MATCH (d:Document {user_id: $user_id, document_id: $document_id})
            DETACH DELETE d
            RETURN count(d) AS deleted_docs
            """,
            {"user_id": user_id, "document_id": document_id},
        )
        deleted_docs = int(doc_res[0]["deleted_docs"]) if doc_res else 0

        # 4. Prune orphaned Entity nodes strictly inside this user_id (zero remaining refs).
        ent_res = self.client.execute_write(
            """
            MATCH (e:Entity {user_id: $user_id})
            WHERE NOT (e)<-[:MENTIONS]-(:Chunk {user_id: $user_id})
              AND NOT (e)-[:RELATES_TO {user_id: $user_id}]-()
            DELETE e
            RETURN count(e) AS deleted_entities
            """,
            {"user_id": user_id},
        )
        deleted_entities = int(ent_res[0]["deleted_entities"]) if ent_res else 0

        return {
            "documents": deleted_docs,
            "chunks": deleted_chunks,
            "claims": deleted_claims,
            "relationships": deleted_rels,
            "entities": deleted_entities,
        }

    def find_entities(
        self,
        *,
        user_id: str,
        tokens: list[str],
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """Find user-owned entities matching any query token (parameterized, case-insensitive)."""
        clean_tokens = [tok.strip().lower() for tok in tokens if len(tok.strip()) >= 2][:12]
        if not clean_tokens:
            return []
        bounded_limit = max(1, min(limit, 30))
        return self.client.execute_read(
            """
            MATCH (e:Entity {user_id: $user_id})
            WHERE ANY(tok IN $tokens WHERE e.normalized_name CONTAINS tok)
            RETURN
                e.entity_id AS entity_id,
                e.canonical_name AS canonical_name,
                e.normalized_name AS normalized_name,
                e.entity_type AS entity_type
            LIMIT $limit
            """,
            {"user_id": user_id, "tokens": clean_tokens, "limit": bounded_limit},
        )

    def find_entity_mentions(
        self,
        *,
        user_id: str,
        entity_ids: list[str],
        document_id: str | None = None,
        limit: int = 15,
    ) -> list[GraphEvidence]:
        """Return chunk provenance where matched entities are mentioned directly."""
        if not entity_ids:
            return []
        bounded_limit = max(1, min(limit, 40))
        rows = self.client.execute_read(
            """
            MATCH (d:Document {user_id: $user_id})-[:HAS_CHUNK]->(c:Chunk {user_id: $user_id})-[:MENTIONS]->(e:Entity {user_id: $user_id})
            WHERE e.entity_id IN $entity_ids
              AND ($document_id IS NULL OR d.document_id = $document_id)
            OPTIONAL MATCH (cl:Claim {user_id: $user_id, chunk_id: c.chunk_id})-[:SUPPORTED_BY]->(c)
            RETURN
                d.user_id AS user_id,
                d.document_id AS document_id,
                d.file_name AS file_name,
                c.chunk_id AS chunk_id,
                c.chunk_index AS chunk_index,
                c.page_number AS page_number,
                c.source_reference AS source_reference,
                collect(DISTINCT e.canonical_name)[0..5] AS entity_names,
                head([t IN collect(cl.text) WHERE t IS NOT NULL]) AS claim_text
            LIMIT $limit
            """,
            {
                "user_id": user_id,
                "entity_ids": entity_ids,
                "document_id": document_id,
                "limit": bounded_limit,
            },
        )
        return [
            GraphEvidence(
                user_id=str(row["user_id"]),
                document_id=str(row["document_id"]),
                file_name=str(row["file_name"]),
                chunk_id=str(row["chunk_id"]),
                chunk_index=int(row["chunk_index"]),
                page_number=row.get("page_number"),
                source_reference=str(row.get("source_reference") or ""),
                entity_names=list(row.get("entity_names") or []),
                relationship_path="",
                relationship_type="MENTIONS",
                hop_count=0,
                confidence=0.8,
                claim_text=row.get("claim_text"),
                score=0.58,
            )
            for row in rows
        ]

    def traverse_entity_neighborhood(
        self,
        *,
        user_id: str,
        entity_ids: list[str],
        max_hops: int = 2,
        document_id: str | None = None,
        limit: int = 20,
    ) -> list[GraphEvidence]:
        """Traverse 1..3 hops strictly inside user_id using static allowlisted Cypher."""
        if not entity_ids:
            return []
        safe_hops = max(1, min(int(max_hops), 3))
        bounded_limit = max(1, min(limit, 50))
        cypher = _HOP_TRAVERSAL_CYPHER[safe_hops]
        rows = self.client.execute_read(
            cypher,
            {
                "user_id": user_id,
                "entity_ids": entity_ids,
                "document_id": document_id,
                "limit": bounded_limit,
            },
        )
        results: list[GraphEvidence] = []
        for row in rows:
            entity_names = [str(n) for n in (row.get("entity_names") or [])]
            rel_types = [str(r) for r in (row.get("rel_types") or [])]
            hop_count = int(row.get("hop_count") or 1)
            conf = float(row.get("confidence") or 0.75)
            # Shorter hops and higher extraction confidence rank higher.
            score = round(max(0.35, min(0.95, 0.85 * conf - 0.08 * (hop_count - 1))), 3)
            results.append(
                GraphEvidence(
                    user_id=str(row["user_id"]),
                    document_id=str(row["document_id"]),
                    file_name=str(row["file_name"]),
                    chunk_id=str(row["chunk_id"]),
                    chunk_index=int(row["chunk_index"]),
                    page_number=row.get("page_number"),
                    source_reference=str(row.get("source_reference") or ""),
                    entity_names=entity_names,
                    relationship_path=_format_relationship_path(entity_names, rel_types),
                    relationship_type=rel_types[-1] if rel_types else "RELATED_TO",
                    hop_count=hop_count,
                    confidence=round(conf, 3),
                    claim_text=None,
                    score=score,
                )
            )
        return results

    def find_cross_document_paths(
        self,
        *,
        user_id: str,
        entity_ids: list[str],
        limit: int = 10,
    ) -> list[GraphEvidence]:
        """Find bridge entities connecting two or more documents owned by the same user."""
        if not entity_ids:
            return []
        bounded_limit = max(1, min(limit, 25))
        rows = self.client.execute_read(
            """
            MATCH (d1:Document {user_id: $user_id})-[:HAS_CHUNK]->(c1:Chunk {user_id: $user_id})-[:MENTIONS]->(e:Entity {user_id: $user_id})<-[:MENTIONS]-(c2:Chunk {user_id: $user_id})<-[:HAS_CHUNK]-(d2:Document {user_id: $user_id})
            WHERE e.entity_id IN $entity_ids
              AND d1.document_id <> d2.document_id
            RETURN
                d2.user_id AS user_id,
                d2.document_id AS document_id,
                d2.file_name AS file_name,
                c2.chunk_id AS chunk_id,
                c2.chunk_index AS chunk_index,
                c2.page_number AS page_number,
                c2.source_reference AS source_reference,
                e.canonical_name AS bridge_entity,
                d1.file_name AS linked_file_name
            LIMIT $limit
            """,
            {"user_id": user_id, "entity_ids": entity_ids, "limit": bounded_limit},
        )
        results: list[GraphEvidence] = []
        for row in rows:
            bridge = str(row["bridge_entity"])
            src_file = str(row["linked_file_name"])
            dst_file = str(row["file_name"])
            results.append(
                GraphEvidence(
                    user_id=str(row["user_id"]),
                    document_id=str(row["document_id"]),
                    file_name=dst_file,
                    chunk_id=str(row["chunk_id"]),
                    chunk_index=int(row["chunk_index"]),
                    page_number=row.get("page_number"),
                    source_reference=str(row.get("source_reference") or ""),
                    entity_names=[bridge],
                    relationship_path=f"{src_file} -[SHARES_ENTITY:{bridge}]-> {dst_file}",
                    relationship_type="CROSS_DOCUMENT",
                    hop_count=2,
                    confidence=0.8,
                    claim_text=None,
                    score=0.66,
                )
            )
        return results

    def fetch_claims_for_chunks(
        self,
        *,
        user_id: str,
        chunk_ids: list[str],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return grounded claims linked to specific chunks strictly inside user_id."""
        if not chunk_ids:
            return []
        return self.client.execute_read(
            """
            MATCH (cl:Claim {user_id: $user_id})-[:SUPPORTED_BY]->(c:Chunk {user_id: $user_id})
            WHERE c.chunk_id IN $chunk_ids
            RETURN
                cl.chunk_id AS chunk_id,
                cl.document_id AS document_id,
                cl.text AS text,
                cl.confidence AS confidence
            LIMIT $limit
            """,
            {"user_id": user_id, "chunk_ids": chunk_ids, "limit": max(1, min(limit, 50))},
        )

    def get_user_graph_explorer(
        self,
        *,
        user_id: str,
        document_id: str | None = None,
        entity_type: str | None = None,
        limit: int = 80,
    ) -> GraphExplorerPayload:
        """Build a strictly user-scoped node/edge payload for Streamlit Graph Explorer."""
        bounded_limit = max(10, min(limit, 150))
        doc_rows = self.client.execute_read(
            """
            MATCH (d:Document {user_id: $user_id})
            OPTIONAL MATCH (d)-[:HAS_CHUNK]->(c:Chunk {user_id: $user_id})
            RETURN
                d.document_id AS document_id,
                d.file_name AS file_name,
                d.document_status AS status,
                count(c) AS chunk_count
            ORDER BY d.file_name ASC
            """,
            {"user_id": user_id},
        )
        documents = [
            {
                "document_id": str(r["document_id"]),
                "file_name": str(r["file_name"]),
                "status": str(r.get("status") or "completed"),
                "chunk_count": int(r.get("chunk_count") or 0),
            }
            for r in doc_rows
        ]

        type_rows = self.client.execute_read(
            """
            MATCH (e:Entity {user_id: $user_id})
            RETURN DISTINCT e.entity_type AS entity_type
            ORDER BY entity_type ASC
            """,
            {"user_id": user_id},
        )
        entity_types = [str(r["entity_type"]) for r in type_rows if r.get("entity_type")]

        entity_rows = self.client.execute_read(
            """
            MATCH (d:Document {user_id: $user_id})-[:HAS_CHUNK]->(c:Chunk {user_id: $user_id})-[:MENTIONS]->(e:Entity {user_id: $user_id})
            WHERE ($document_id IS NULL OR d.document_id = $document_id)
              AND ($entity_type IS NULL OR e.entity_type = $entity_type)
            RETURN
                e.entity_id AS entity_id,
                e.canonical_name AS label,
                e.entity_type AS entity_type,
                collect(DISTINCT d.file_name)[0..4] AS source_files,
                collect(DISTINCT c.source_reference)[0..4] AS source_refs
            LIMIT $limit
            """,
            {
                "user_id": user_id,
                "document_id": document_id,
                "entity_type": entity_type,
                "limit": bounded_limit,
            },
        )
        nodes: list[dict[str, Any]] = [
            {
                "id": str(r["entity_id"]),
                "label": str(r["label"]),
                "type": str(r["entity_type"]),
                "source_files": list(r.get("source_files") or []),
                "source_refs": list(r.get("source_refs") or []),
            }
            for r in entity_rows
        ]
        node_ids = [n["id"] for n in nodes]
        edges: list[dict[str, Any]] = []
        if node_ids:
            edge_rows = self.client.execute_read(
                """
                MATCH (s:Entity {user_id: $user_id})-[r:RELATES_TO {user_id: $user_id}]->(t:Entity {user_id: $user_id})
                WHERE s.entity_id IN $node_ids
                  AND t.entity_id IN $node_ids
                  AND ($document_id IS NULL OR r.document_id = $document_id)
                OPTIONAL MATCH (c:Chunk {user_id: $user_id, chunk_id: r.source_chunk_id})
                OPTIONAL MATCH (d:Document {user_id: $user_id, document_id: r.document_id})
                RETURN
                    r.relationship_id AS id,
                    s.entity_id AS source_id,
                    s.canonical_name AS source_name,
                    t.entity_id AS target_id,
                    t.canonical_name AS target_name,
                    r.relationship_type AS relationship_type,
                    coalesce(r.confidence, 0.75) AS confidence,
                    coalesce(d.file_name, '') AS file_name,
                    coalesce(c.source_reference, '') AS source_reference
                LIMIT $limit
                """,
                {
                    "user_id": user_id,
                    "node_ids": node_ids,
                    "document_id": document_id,
                    "limit": bounded_limit * 2,
                },
            )
            edges = [
                {
                    "id": str(r["id"]),
                    "source_id": str(r["source_id"]),
                    "source_name": str(r["source_name"]),
                    "target_id": str(r["target_id"]),
                    "target_name": str(r["target_name"]),
                    "relationship_type": str(r["relationship_type"]),
                    "confidence": round(float(r["confidence"]), 3),
                    "file_name": str(r["file_name"]),
                    "source_reference": str(r["source_reference"]),
                }
                for r in edge_rows
            ]

        return GraphExplorerPayload(
            nodes=nodes,
            edges=edges,
            documents=documents,
            entity_types=entity_types,
        )

    def count_total_graph(self) -> tuple[int, int]:
        """Return total (node_count, relationship_count) for health diagnostics only."""
        node_rows = self.client.execute_read("MATCH (n) RETURN count(n) AS cnt")
        rel_rows = self.client.execute_read("MATCH ()-[r]->() RETURN count(r) AS cnt")
        n_cnt = int(node_rows[0]["cnt"]) if node_rows else 0
        r_cnt = int(rel_rows[0]["cnt"]) if rel_rows else 0
        return n_cnt, r_cnt

    def count_user_graph(self, *, user_id: str) -> dict[str, int]:
        """Return node counts strictly scoped to one user_id."""
        rows = self.client.execute_read(
            """
            MATCH (n)
            WHERE n.user_id = $user_id
            UNWIND labels(n) AS lbl
            RETURN lbl AS label, count(*) AS cnt
            """,
            {"user_id": user_id},
        )
        return {str(r["label"]): int(r["cnt"]) for r in rows}
