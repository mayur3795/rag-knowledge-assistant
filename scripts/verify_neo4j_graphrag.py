"""Live Neo4j Community verification: schema, learning graph, multi-hop, security, and cleanup.

Strictly uses synthetic tenant IDs prefixed with `phase12_test_` and deletes ONLY
those synthetic records at exit. Never touches real user data or prints secrets.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.graph.entity_resolver import (
    make_chunk_id,
    make_entity_id,
    make_relationship_id,
    normalize_entity_name,
)
from src.graph.graph_config import GraphConfig
from src.graph.graph_health import check_graph_health
from src.graph.graph_models import ResolvedClaim, ResolvedEntity, ResolvedRelationship
from src.graph.graph_repository import GraphRepository
from src.graph.graph_schema import ensure_graph_schema
from src.graph.neo4j_client import Neo4jClient

USER_A = "phase12_test_user_a"
USER_B = "phase12_test_user_b"
DOC_A1 = "phase12_test_doc_a1"
DOC_A2 = "phase12_test_doc_a2"
DOC_B1 = "phase12_test_doc_b1"


def _ent(user_id: str, name: str, ent_type: str) -> ResolvedEntity:
    norm = normalize_entity_name(name)
    return ResolvedEntity(
        entity_id=make_entity_id(user_id, ent_type, norm),
        user_id=user_id,
        canonical_name=name,
        normalized_name=norm,
        entity_type=ent_type,
    )


def _rel(
    user_id: str,
    src: ResolvedEntity,
    dst: ResolvedEntity,
    rel_type: str,
    doc_id: str,
    chunk_id: str,
    conf: float = 0.9,
) -> ResolvedRelationship:
    return ResolvedRelationship(
        relationship_id=make_relationship_id(user_id, src.entity_id, rel_type, dst.entity_id, chunk_id),
        user_id=user_id,
        source_entity_id=src.entity_id,
        source_name=src.canonical_name,
        target_entity_id=dst.entity_id,
        target_name=dst.canonical_name,
        relationship_type=rel_type,
        source_chunk_id=chunk_id,
        document_id=doc_id,
        confidence=conf,
        extraction_version="phase12-verify-v1",
    )


def cleanup_synthetic(client: Neo4jClient) -> None:
    """Remove strictly synthetic Phase 12 verification nodes/relationships."""
    client.execute_write(
        "MATCH (n) WHERE n.user_id IN $uids DETACH DELETE n",
        {"uids": [USER_A, USER_B]},
    )


def main() -> int:
    cfg = GraphConfig.from_env()
    client = Neo4jClient(cfg)
    results: dict[str, object] = {}

    try:
        health = check_graph_health(client)
        results["health"] = {
            "available": health.available,
            "uri": health.uri,
            "database": health.database,
            "detail": health.detail,
        }
        if not health.available:
            print(json.dumps(results, indent=2))
            return 1

        results["schema_statements"] = ensure_graph_schema(client)
        repo = GraphRepository(client)

        # Clean any stale prior run first
        cleanup_synthetic(client)

        # Seed isolated synthetic multi-hop + cross-document graph for User A and User B
        ts = "2026-12-22T00:00:00Z"
        repo.upsert_document_and_chunks(
            user_id=USER_A,
            document_id=DOC_A1,
            file_name="orion_arch.pdf",
            document_status="completed",
            created_at=ts,
            chunks=[
                {"chunk_id": make_chunk_id(DOC_A1, 0), "chunk_index": 0, "page_number": 1, "source_reference": "orion_arch.pdf (Page 1, Chunk 0)"},
                {"chunk_id": make_chunk_id(DOC_A1, 1), "chunk_index": 1, "page_number": 2, "source_reference": "orion_arch.pdf (Page 2, Chunk 1)"},
            ],
        )
        repo.upsert_document_and_chunks(
            user_id=USER_A,
            document_id=DOC_A2,
            file_name="ops_runbook.pdf",
            document_status="completed",
            created_at=ts,
            chunks=[
                {"chunk_id": make_chunk_id(DOC_A2, 0), "chunk_index": 0, "page_number": 1, "source_reference": "ops_runbook.pdf (Page 1, Chunk 0)"},
            ],
        )
        repo.upsert_document_and_chunks(
            user_id=USER_B,
            document_id=DOC_B1,
            file_name="secret_b.pdf",
            document_status="completed",
            created_at=ts,
            chunks=[
                {"chunk_id": make_chunk_id(DOC_B1, 0), "chunk_index": 0, "page_number": 1, "source_reference": "secret_b.pdf (Page 1, Chunk 0)"},
            ],
        )

        # User A graph: Orion -[USES]-> pgvector -[DEPENDS_ON]-> PostgreSQL; shared Orion across DOC_A1 & DOC_A2
        e_orion_a = _ent(USER_A, "Orion", "PRODUCT")
        e_pgvec_a = _ent(USER_A, "pgvector", "TECHNOLOGY")
        e_pg_a = _ent(USER_A, "PostgreSQL", "TECHNOLOGY")
        e_northstar_a = _ent(USER_A, "Northstar Labs", "ORGANIZATION")

        repo.upsert_chunk_graph(
            user_id=USER_A,
            document_id=DOC_A1,
            chunk_id=make_chunk_id(DOC_A1, 0),
            entities=[e_orion_a, e_pgvec_a, e_pg_a],
            relationships=[
                _rel(USER_A, e_orion_a, e_pgvec_a, "USES", DOC_A1, make_chunk_id(DOC_A1, 0), 0.92),
                _rel(USER_A, e_pgvec_a, e_pg_a, "DEPENDS_ON", DOC_A1, make_chunk_id(DOC_A1, 0), 0.95),
            ],
            claims=[
                ResolvedClaim(
                    claim_id="phase12_test_clm_1",
                    user_id=USER_A,
                    document_id=DOC_A1,
                    chunk_id=make_chunk_id(DOC_A1, 0),
                    text="Orion uses pgvector running on PostgreSQL.",
                    confidence=0.92,
                    extraction_version="phase12-verify-v1",
                )
            ],
            extraction_version="phase12-verify-v1",
        )
        repo.upsert_chunk_graph(
            user_id=USER_A,
            document_id=DOC_A2,
            chunk_id=make_chunk_id(DOC_A2, 0),
            entities=[e_orion_a, e_northstar_a],
            relationships=[
                _rel(USER_A, e_orion_a, e_northstar_a, "CREATED_BY", DOC_A2, make_chunk_id(DOC_A2, 0), 0.88),
            ],
            claims=[],
            extraction_version="phase12-verify-v1",
        )

        # User B graph: identically named "Orion" entity MUST stay completely isolated!
        e_orion_b = _ent(USER_B, "Orion", "PRODUCT")
        e_secret_b = _ent(USER_B, "Project Obsidian", "PRODUCT")
        repo.upsert_chunk_graph(
            user_id=USER_B,
            document_id=DOC_B1,
            chunk_id=make_chunk_id(DOC_B1, 0),
            entities=[e_orion_b, e_secret_b],
            relationships=[
                _rel(USER_B, e_orion_b, e_secret_b, "SUPPORTS", DOC_B1, make_chunk_id(DOC_B1, 0), 0.99),
            ],
            claims=[],
            extraction_version="phase12-verify-v1",
        )

        # 1. Verify User A 2-hop multi-hop traversal reaches PostgreSQL
        t0 = time.perf_counter()
        hops_a = repo.traverse_entity_neighborhood(user_id=USER_A, entity_ids=[e_orion_a.entity_id], max_hops=2)
        traversal_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        paths_a = [h.relationship_path for h in hops_a]
        assert any("PostgreSQL" in p for p in paths_a), f"Expected 2-hop path to PostgreSQL, got {paths_a}"
        assert all("Obsidian" not in p for p in paths_a), "CROSS-USER LEAK DETECTED!"

        # 2. Verify cross-document bridge lookup
        cross_a = repo.find_cross_document_paths(user_id=USER_A, entity_ids=[e_orion_a.entity_id])
        assert len(cross_a) >= 1, "Expected cross-document bridge on Orion for User A"

        # 3. Verify User B cannot see User A's entities via identical name "Orion"
        found_b = repo.find_entities(user_id=USER_B, tokens=["pgvector", "postgresql"])
        assert found_b == [], f"CROSS-USER LEAK in find_entities: {found_b}"
        assert e_orion_a.entity_id != e_orion_b.entity_id

        # 4. Verify Cypher injection payload returns zero unintended actions
        inj = repo.find_entities(user_id=USER_A, tokens=["' OR 1=1 //", "Obsidian"])
        assert inj == [], f"Unexpected injection result: {inj}"

        # 5. Verify Explorer payload isolation
        explorer_a = repo.get_user_graph_explorer(user_id=USER_A)
        assert all(n["label"] != "Project Obsidian" for n in explorer_a.nodes)

        # 6. Verify deleting DOC_A2 deletes Northstar Labs (orphan) while preserving Orion (shared with DOC_A1) and User B
        del_summary = repo.delete_document_graph(user_id=USER_A, document_id=DOC_A2)
        remaining_a = {r["canonical_name"] for r in repo.find_entities(user_id=USER_A, tokens=["orion", "northstar", "pgvector"])}
        assert "Orion" in remaining_a, "Shared entity Orion was wrongly deleted!"
        assert "pgvector" in remaining_a, "Unrelated entity pgvector was wrongly deleted!"
        assert "Northstar Labs" not in remaining_a, "Orphan entity Northstar Labs was NOT deleted!"
        remaining_b = {r["canonical_name"] for r in repo.find_entities(user_id=USER_B, tokens=["orion", "obsidian"])}
        assert remaining_b == {"Orion", "Project Obsidian"}, f"User B data affected: {remaining_b}"

        # 7. Verify idempotency: re-running DOC_A1 chunk upsert does not duplicate counts
        before_counts = repo.count_user_graph(user_id=USER_A)
        repo.upsert_chunk_graph(
            user_id=USER_A,
            document_id=DOC_A1,
            chunk_id=make_chunk_id(DOC_A1, 0),
            entities=[e_orion_a, e_pgvec_a, e_pg_a],
            relationships=[
                _rel(USER_A, e_orion_a, e_pgvec_a, "USES", DOC_A1, make_chunk_id(DOC_A1, 0), 0.92),
                _rel(USER_A, e_pgvec_a, e_pg_a, "DEPENDS_ON", DOC_A1, make_chunk_id(DOC_A1, 0), 0.95),
            ],
            claims=[],
            extraction_version="phase12-verify-v1",
        )
        after_counts = repo.count_user_graph(user_id=USER_A)
        assert before_counts == after_counts, f"Idempotency failed: {before_counts} != {after_counts}"

        results["checks"] = {
            "two_hop_traversal_ms": traversal_ms,
            "paths_sample": paths_a[:4],
            "cross_document_bridges": len(cross_a),
            "tenant_isolation": "PASS",
            "cypher_injection_guard": "PASS",
            "explorer_isolation": "PASS",
            "orphan_only_deletion": del_summary,
            "idempotent_upsert": "PASS",
        }
        print(json.dumps(results, indent=2))
        return 0
    finally:
        cleanup_synthetic(client)
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
