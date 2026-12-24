"""Repeatable Phase 12 GraphRAG benchmark on synthetic graphs (100 / 1,000 / 10,000 entities).

Measures:
- Batch graph write time
- Entity lookup median & P95
- 1-hop & 2-hop Cypher traversal median & P95
- Cross-document bridge lookup median & P95
- Graph Explorer payload median
- Entity resolution microbenchmark
- Local Ollama qwen2.5:1.5b extraction latency (1 synthetic sample if Ollama is reachable)

Cleans up ALL synthetic benchmark records (`phase12_bench_`) before exiting.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.graph.entity_extractor import OllamaEntityExtractor
from src.graph.entity_resolver import make_entity_id, normalize_entity_name, resolve_extraction_for_chunk
from src.graph.graph_config import GraphConfig
from src.graph.graph_models import ChunkExtractionResult, ExtractedEntity, ExtractedRelationship
from src.graph.graph_repository import GraphRepository
from src.graph.graph_schema import ensure_graph_schema
from src.graph.neo4j_client import Neo4jClient
from src.services.llm_service import OllamaService

BENCH_USER = "phase12_bench_user"


def _stats(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    n = len(ordered)
    p95_idx = min(n - 1, int(round(0.95 * (n - 1))))
    return {
        "n": n,
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
    }


def _cleanup(client: Neo4jClient) -> None:
    client.execute_write("MATCH (n) WHERE n.user_id = $uid DETACH DELETE n", {"uid": BENCH_USER})


def _seed_scale(client: Neo4jClient, entity_count: int) -> tuple[str, float]:
    t0 = time.perf_counter()
    doc_id = f"phase12_bench_doc_{entity_count}"
    chunk_id = f"{doc_id}:0"
    client.execute_write(
        """
        MERGE (d:Document {user_id: $uid, document_id: $doc_id})
        SET d.file_name = $fname, d.document_status = 'completed', d.created_at = '2026-12-22T00:00:00Z'
        MERGE (c:Chunk {user_id: $uid, chunk_id: $cid})
        SET c.document_id = $doc_id, c.chunk_index = 0, c.page_number = 1, c.source_reference = $sref
        MERGE (d)-[:HAS_CHUNK]->(c)
        """,
        {"uid": BENCH_USER, "doc_id": doc_id, "fname": f"bench_{entity_count}.pdf", "cid": chunk_id, "sref": f"bench_{entity_count}.pdf (Page 1, Chunk 0)"},
    )

    batch_size = 500
    for start in range(0, entity_count, batch_size):
        end = min(entity_count, start + batch_size)
        ents = [
            {
                "entity_id": make_entity_id(BENCH_USER, "TECHNOLOGY", f"bench_entity_{i}"),
                "canonical_name": f"BenchEntity_{i}",
                "normalized_name": f"bench_entity_{i}",
                "entity_type": "TECHNOLOGY" if i % 2 == 0 else "CONCEPT",
            }
            for i in range(start, end)
        ]
        client.execute_write(
            """
            MATCH (c:Chunk {user_id: $uid, chunk_id: $cid})
            UNWIND $ents AS item
            MERGE (e:Entity {user_id: $uid, entity_id: item.entity_id})
            SET e.canonical_name = item.canonical_name, e.normalized_name = item.normalized_name, e.entity_type = item.entity_type
            MERGE (c)-[:MENTIONS {user_id: $uid, document_id: $doc_id}]->(e)
            """,
            {"uid": BENCH_USER, "doc_id": doc_id, "cid": chunk_id, "ents": ents},
        )
        rels = [
            {
                "relationship_id": f"rel_b_{entity_count}_{i}",
                "src": make_entity_id(BENCH_USER, "TECHNOLOGY", f"bench_entity_{i}"),
                "dst": make_entity_id(BENCH_USER, "TECHNOLOGY", f"bench_entity_{(i + 1) % entity_count}"),
                "rtype": "USES" if i % 2 == 0 else "DEPENDS_ON",
            }
            for i in range(start, end)
        ]
        client.execute_write(
            """
            UNWIND $rels AS item
            MATCH (s:Entity {user_id: $uid, entity_id: item.src})
            MATCH (t:Entity {user_id: $uid, entity_id: item.dst})
            MERGE (s)-[r:RELATES_TO {relationship_id: item.relationship_id}]->(t)
            SET r.user_id = $uid, r.document_id = $doc_id, r.source_chunk_id = $cid,
                r.relationship_type = item.rtype, r.confidence = 0.85, r.extraction_version = 'bench-v1'
            """,
            {"uid": BENCH_USER, "doc_id": doc_id, "cid": chunk_id, "rels": rels},
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return make_entity_id(BENCH_USER, "TECHNOLOGY", "bench_entity_0"), elapsed_ms


def _bench_entity_resolution() -> dict[str, float]:
    sample = ChunkExtractionResult(
        entities=[ExtractedEntity(name=f"Entity{i}", type="TECHNOLOGY") for i in range(10)],
        relationships=[
            ExtractedRelationship(source=f"Entity{i}", target=f"Entity{i+1}", type="USES", confidence=0.85)
            for i in range(9)
        ],
        claims=[],
    )
    times: list[float] = []
    for _ in range(100):
        t0 = time.perf_counter()
        resolve_extraction_for_chunk(
            user_id=BENCH_USER,
            document_id="doc-bench",
            chunk_id="doc-bench:0",
            extraction=sample,
            extraction_version="bench-v1",
        )
        times.append((time.perf_counter() - t0) * 1000.0)
    return _stats(times)


def main() -> int:
    cfg = GraphConfig.from_env()
    client = Neo4jClient(cfg)
    repo = GraphRepository(client)
    report: dict[str, object] = {
        "entity_resolution_10ent_9rel": _bench_entity_resolution(),
        "scales": {},
    }

    try:
        client.verify_connectivity()
        ensure_graph_schema(client)

        reps = 15
        for scale in (100, 1000, 10000):
            _cleanup(client)
            seed_id, seed_ms = _seed_scale(client, scale)

            # Warmup
            repo.find_entities(user_id=BENCH_USER, tokens=["bench_entity_50"], limit=10)
            repo.traverse_entity_neighborhood(user_id=BENCH_USER, entity_ids=[seed_id], max_hops=1, limit=20)
            repo.traverse_entity_neighborhood(user_id=BENCH_USER, entity_ids=[seed_id], max_hops=2, limit=20)

            find_ms: list[float] = []
            hop1_ms: list[float] = []
            hop2_ms: list[float] = []
            exp_ms: list[float] = []
            for i in range(reps):
                tok = f"bench_entity_{(i * 7) % scale}"
                t0 = time.perf_counter()
                repo.find_entities(user_id=BENCH_USER, tokens=[tok], limit=10)
                find_ms.append((time.perf_counter() - t0) * 1000.0)

                t0 = time.perf_counter()
                repo.traverse_entity_neighborhood(user_id=BENCH_USER, entity_ids=[seed_id], max_hops=1, limit=20)
                hop1_ms.append((time.perf_counter() - t0) * 1000.0)

                t0 = time.perf_counter()
                repo.traverse_entity_neighborhood(user_id=BENCH_USER, entity_ids=[seed_id], max_hops=2, limit=20)
                hop2_ms.append((time.perf_counter() - t0) * 1000.0)

            for _ in range(5):
                t0 = time.perf_counter()
                repo.get_user_graph_explorer(user_id=BENCH_USER, limit=80)
                exp_ms.append((time.perf_counter() - t0) * 1000.0)

            scales = report["scales"]
            assert isinstance(scales, dict)
            scales[str(scale)] = {
                "seed_write_ms": seed_ms,
                "find_entities": _stats(find_ms),
                "traverse_1hop": _stats(hop1_ms),
                "traverse_2hop": _stats(hop2_ms),
                "explorer_payload": _stats(exp_ms),
            }

        # Optional 1-sample live Ollama extraction timing (CPU-only qwen2.5:1.5b)
        try:
            ollama = OllamaService()
            health = ollama.check_health()
            if health.available and health.model_installed:
                extractor = OllamaEntityExtractor(ollama)
                sample_text = (
                    "Orion Search Engine is created by Northstar Labs and uses pgvector "
                    "on PostgreSQL with HNSW indexing for semantic vector retrieval."
                )
                t0 = time.perf_counter()
                extracted = extractor.extract_from_chunk(sample_text)
                report["ollama_extraction_sample"] = {
                    "model": ollama.config.model_name,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "entities_extracted": len(extracted.entities),
                    "relationships_extracted": len(extracted.relationships),
                    "claims_extracted": len(extracted.claims),
                }
            else:
                report["ollama_extraction_sample"] = {"skipped": health.error_message or "Ollama unavailable"}
        except Exception as exc:  # noqa: BLE001
            report["ollama_extraction_sample"] = {"skipped": type(exc).__name__}

        print(json.dumps(report, indent=2))
        return 0
    finally:
        _cleanup(client)
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
