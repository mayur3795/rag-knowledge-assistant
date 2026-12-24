"""Deterministic local portfolio demo seed/cleanup script for Neo4j GraphRAG.

Uses strictly synthetic tenant `demo_portfolio_user` so real user documents are NEVER touched.

Usage:
  .venv\\Scripts\\python.exe scripts/demo_graphrag_seed.py --setup
  .venv\\Scripts\\python.exe scripts/demo_graphrag_seed.py --cleanup
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.graph.entity_resolver import make_chunk_id, make_entity_id, make_relationship_id, normalize_entity_name
from src.graph.graph_config import GraphConfig
from src.graph.graph_models import ResolvedClaim, ResolvedEntity, ResolvedRelationship
from src.graph.graph_repository import GraphRepository
from src.graph.graph_schema import ensure_graph_schema
from src.graph.neo4j_client import Neo4jClient

DEMO_USER = "demo_portfolio_user"
DOC_POLICY = "demo-doc-policy-0001"
DOC_ARCH = "demo-doc-arch-0002"
DOC_OPS = "demo-doc-ops-0003"


def _ent(name: str, etype: str) -> ResolvedEntity:
    norm = normalize_entity_name(name)
    return ResolvedEntity(
        entity_id=make_entity_id(DEMO_USER, etype, norm),
        user_id=DEMO_USER,
        canonical_name=name,
        normalized_name=norm,
        entity_type=etype,
    )


def _rel(src: ResolvedEntity, dst: ResolvedEntity, rtype: str, doc_id: str, chunk_id: str, conf: float = 0.92) -> ResolvedRelationship:
    return ResolvedRelationship(
        relationship_id=make_relationship_id(DEMO_USER, src.entity_id, rtype, dst.entity_id, chunk_id),
        user_id=DEMO_USER,
        source_entity_id=src.entity_id,
        source_name=src.canonical_name,
        target_entity_id=dst.entity_id,
        target_name=dst.canonical_name,
        relationship_type=rtype,
        source_chunk_id=chunk_id,
        document_id=doc_id,
        confidence=conf,
        extraction_version="phase13-demo-v1",
    )


def setup_demo(client: Neo4jClient) -> dict[str, object]:
    ensure_graph_schema(client)
    repo = GraphRepository(client)
    cleanup_demo(client)

    ts = "2026-12-22T00:00:00Z"
    docs = [
        (DOC_POLICY, "company_policy.pdf", "company_policy.pdf (Page 1, Chunk 0)"),
        (DOC_ARCH, "technical_documentation.pdf", "technical_documentation.pdf (Page 1, Chunk 0)"),
        (DOC_OPS, "ops_runbook.pdf", "ops_runbook.pdf (Page 2, Chunk 0)"),
    ]
    for doc_id, fname, sref in docs:
        repo.upsert_document_and_chunks(
            user_id=DEMO_USER,
            document_id=doc_id,
            file_name=fname,
            document_status="completed",
            created_at=ts,
            chunks=[{"chunk_id": make_chunk_id(doc_id, 0), "chunk_index": 0, "page_number": 1, "source_reference": sref}],
        )

    e_ns = _ent("Northstar Labs", "ORGANIZATION")
    e_orion = _ent("Orion Search Engine", "PRODUCT")
    e_pgvec = _ent("pgvector", "TECHNOLOGY")
    e_pg = _ent("PostgreSQL", "TECHNOLOGY")
    e_hnsw = _ent("HNSW", "CONCEPT")
    e_ollama = _ent("Ollama", "TECHNOLOGY")
    e_neo4j = _ent("Neo4j Community Edition", "TECHNOLOGY")
    e_docker = _ent("Docker", "TECHNOLOGY")

    repo.upsert_chunk_graph(
        user_id=DEMO_USER,
        document_id=DOC_POLICY,
        chunk_id=make_chunk_id(DOC_POLICY, 0),
        entities=[e_ns, e_orion],
        relationships=[_rel(e_orion, e_ns, "CREATED_BY", DOC_POLICY, make_chunk_id(DOC_POLICY, 0), 0.95)],
        claims=[
            ResolvedClaim(
                claim_id="demo_clm_1",
                user_id=DEMO_USER,
                document_id=DOC_POLICY,
                chunk_id=make_chunk_id(DOC_POLICY, 0),
                text="Orion Search Engine is maintained by Northstar Labs under internal policy.",
                confidence=0.95,
                extraction_version="phase13-demo-v1",
            )
        ],
        extraction_version="phase13-demo-v1",
    )
    repo.upsert_chunk_graph(
        user_id=DEMO_USER,
        document_id=DOC_ARCH,
        chunk_id=make_chunk_id(DOC_ARCH, 0),
        entities=[e_orion, e_pgvec, e_pg, e_hnsw, e_ollama],
        relationships=[
            _rel(e_orion, e_pgvec, "USES", DOC_ARCH, make_chunk_id(DOC_ARCH, 0), 0.94),
            _rel(e_pgvec, e_pg, "DEPENDS_ON", DOC_ARCH, make_chunk_id(DOC_ARCH, 0), 0.96),
            _rel(e_pgvec, e_hnsw, "USES", DOC_ARCH, make_chunk_id(DOC_ARCH, 0), 0.90),
            _rel(e_orion, e_ollama, "USES", DOC_ARCH, make_chunk_id(DOC_ARCH, 0), 0.91),
        ],
        claims=[],
        extraction_version="phase13-demo-v1",
    )
    repo.upsert_chunk_graph(
        user_id=DEMO_USER,
        document_id=DOC_OPS,
        chunk_id=make_chunk_id(DOC_OPS, 0),
        entities=[e_orion, e_neo4j, e_docker],
        relationships=[
            _rel(e_orion, e_neo4j, "USES", DOC_OPS, make_chunk_id(DOC_OPS, 0), 0.92),
            _rel(e_neo4j, e_docker, "DEPENDS_ON", DOC_OPS, make_chunk_id(DOC_OPS, 0), 0.93),
        ],
        claims=[],
        extraction_version="phase13-demo-v1",
    )
    return {"status": "seeded", "user": DEMO_USER, "counts": repo.count_user_graph(user_id=DEMO_USER)}


def cleanup_demo(client: Neo4jClient) -> dict[str, object]:
    client.execute_write("MATCH (n) WHERE n.user_id = $uid DETACH DELETE n", {"uid": DEMO_USER})
    return {"status": "cleaned", "user": DEMO_USER}


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--setup", action="store_true")
    group.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()

    client = Neo4jClient(GraphConfig.from_env())
    try:
        client.verify_connectivity()
        result = setup_demo(client) if args.setup else cleanup_demo(client)
        print(json.dumps(result, indent=2))
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
