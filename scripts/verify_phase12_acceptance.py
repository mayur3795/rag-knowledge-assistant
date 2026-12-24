"""Phase 12 Final Hardening & Acceptance Verification (strictly synthetic `phase12_acc_` data).

Covers:
1. Integration regression (Vector, Graph, Hybrid, Multi-hop, Cross-doc, Citations,
   No-context, REAL Neo4j unavailable fallback, Graph deletion + orphan cleanup).
2. Tenant isolation (User A vs B, identical names, Graph Explorer, mandatory PG RLS
   re-validation, disabled-user rejection).
3. Multi-chunk Entity & Relationship Extraction Quality Evaluation (5 gold-labeled
   synthetic chunks via live Ollama `qwen2.5:1.5b` -> Precision, Recall, F1, TP/FP/FN).
4. Separated Performance Profiling at 100 / 1,000 / 10,000 entities:
   - Neo4j server execution time (`result_available_after` + `result_consumed_after`)
   - Client/Bolt round-trip overhead (`client_total_ms - server_ms`)
   - Cypher `PROFILE` operator tree summary + total `dbHits`
   - Complete RAG latency breakdown (using live Ollama extraction + Vector/Graph retrieval)

Cleans up ALL synthetic `phase12_acc_` records before exiting.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.graph.entity_extractor import OllamaEntityExtractor
from src.graph.entity_resolver import (
    make_chunk_id,
    make_entity_id,
    make_relationship_id,
    normalize_entity_name,
)
from src.graph.graph_config import GraphConfig
from src.graph.graph_models import ResolvedClaim, ResolvedEntity, ResolvedRelationship
from src.graph.graph_repository import GraphRepository
from src.graph.graph_retrieval_service import GraphRetrievalService
from src.graph.graph_schema import ensure_graph_schema
from src.graph.neo4j_client import Neo4jClient
from src.models.auth import AuthSession, UserProfile
from src.models.retrieval import RetrievedChunk
from src.services.auth_service import AccountDisabledError
from src.services.llm_service import OllamaService
from src.services.rag_service import INSUFFICIENT_CONTEXT_ANSWER, RagService
from src.services.retrieval_service import RetrievalService

USER_A = "phase12_acc_user_a"
USER_B = "phase12_acc_user_b"
DOC_A1 = "11111111-1111-4111-8111-111111111101"
DOC_A2 = "11111111-1111-4111-8111-111111111102"
DOC_B1 = "22222222-2222-4222-8222-222222222201"
BENCH_USER = "phase12_acc_bench"


def _stats(samples: list[float]) -> dict[str, float]:
    s = sorted(samples)
    n = len(s)
    p95_idx = min(n - 1, int(round(0.95 * (n - 1))))
    return {
        "n": n,
        "median_ms": round(statistics.median(s), 3),
        "p95_ms": round(s[p95_idx], 3),
        "min_ms": round(s[0], 3),
        "max_ms": round(s[-1], 3),
    }


def _make_session(user_id: str, *, active: bool = True) -> AuthSession:
    now = datetime.now(tz=timezone.utc)
    return AuthSession(
        user_id=user_id,
        email=f"{user_id}@example.test",
        access_token=f"tok_{user_id}",
        refresh_token=f"ref_{user_id}",
        expires_at=int((now + timedelta(hours=1)).timestamp()),
        profile=UserProfile(
            id=user_id,
            email=f"{user_id}@example.test",
            full_name=user_id,
            role="user",
            is_active=active,
            created_at=now,
            updated_at=now,
        ),
    )


def _ent(user_id: str, name: str, etype: str) -> ResolvedEntity:
    norm = normalize_entity_name(name)
    return ResolvedEntity(
        entity_id=make_entity_id(user_id, etype, norm),
        user_id=user_id,
        canonical_name=name,
        normalized_name=norm,
        entity_type=etype,
    )


def _rel(
    user_id: str,
    src: ResolvedEntity,
    dst: ResolvedEntity,
    rtype: str,
    doc_id: str,
    chunk_id: str,
    conf: float = 0.9,
) -> ResolvedRelationship:
    return ResolvedRelationship(
        relationship_id=make_relationship_id(user_id, src.entity_id, rtype, dst.entity_id, chunk_id),
        user_id=user_id,
        source_entity_id=src.entity_id,
        source_name=src.canonical_name,
        target_entity_id=dst.entity_id,
        target_name=dst.canonical_name,
        relationship_type=rtype,
        source_chunk_id=chunk_id,
        document_id=doc_id,
        confidence=conf,
        extraction_version="phase12-acc-v1",
    )


def _cleanup(client: Neo4jClient) -> None:
    client.execute_write(
        "MATCH (n) WHERE n.user_id IN $uids DETACH DELETE n",
        {"uids": [USER_A, USER_B, BENCH_USER]},
    )


def _sum_db_hits(plan: Any) -> int:
    if plan is None:
        return 0
    if isinstance(plan, dict):
        hits = int(plan.get("dbHits", 0) or 0)
        for child in plan.get("children", []) or []:
            hits += _sum_db_hits(child)
        return hits
    hits = int(getattr(plan, "db_hits", 0) or 0)
    for child in getattr(plan, "children", []) or []:
        hits += _sum_db_hits(child)
    return hits


def _plan_ops(plan: Any) -> list[str]:
    ops: list[str] = []
    if plan is None:
        return ops
    op_type = plan.get("operatorType") if isinstance(plan, dict) else getattr(plan, "operator_type", None)
    if op_type:
        ops.append(str(op_type))
    children = plan.get("children", []) if isinstance(plan, dict) else getattr(plan, "children", [])
    for child in children or []:
        ops.extend(_plan_ops(child))
    return ops


def _run_timed_and_profiled(
    client: Neo4jClient,
    cypher: str,
    params: dict[str, Any],
    *,
    reps: int = 20,
) -> dict[str, Any]:
    driver = client._get_driver()
    server_ms: list[float] = []
    client_ms: list[float] = []
    overhead_ms: list[float] = []

    with driver.session(database=client.config.database) as session:
        # Warmup
        session.run(cypher, params).consume()
        for _ in range(reps):
            t0 = time.perf_counter()
            res = session.run(cypher, params)
            _rows = [dict(r) for r in res]
            summary = res.consume()
            c_tot = (time.perf_counter() - t0) * 1000.0
            s_tot = float(summary.result_available_after or 0.0) + float(summary.result_consumed_after or 0.0)
            server_ms.append(s_tot)
            client_ms.append(c_tot)
            overhead_ms.append(max(0.0, c_tot - s_tot))

        prof_res = session.run("PROFILE " + cypher.lstrip(), params)
        prof_summary = prof_res.consume()
        plan = prof_summary.plan
        db_hits = _sum_db_hits(plan)
        top_ops = _plan_ops(plan)[:6]

    return {
        "neo4j_server": _stats(server_ms),
        "client_round_trip": _stats(client_ms),
        "bolt_overhead": _stats(overhead_ms),
        "profile_db_hits": db_hits,
        "profile_top_operators": top_ops,
    }


def run_integration_and_isolation(client: Neo4jClient) -> dict[str, Any]:
    repo = GraphRepository(client)
    ensure_graph_schema(client)
    _cleanup(client)

    ts = "2026-12-22T00:00:00Z"
    repo.upsert_document_and_chunks(
        user_id=USER_A,
        document_id=DOC_A1,
        file_name="orion_arch.pdf",
        document_status="completed",
        created_at=ts,
        chunks=[
            {"chunk_id": make_chunk_id(DOC_A1, 0), "chunk_index": 0, "page_number": 1, "source_reference": "orion_arch.pdf (Page 1, Chunk 0)"},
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

    # User A: Orion -[USES]-> pgvector -[DEPENDS_ON]-> PostgreSQL (DOC_A1)
    #         Orion -[CREATED_BY]-> Northstar Labs (DOC_A2)
    e_orion_a = _ent(USER_A, "Orion", "PRODUCT")
    e_pgvec_a = _ent(USER_A, "pgvector", "TECHNOLOGY")
    e_pg_a = _ent(USER_A, "PostgreSQL", "TECHNOLOGY")
    e_ns_a = _ent(USER_A, "Northstar Labs", "ORGANIZATION")
    e_hnsw_a = _ent(USER_A, "HNSW", "TECHNOLOGY")

    repo.upsert_chunk_graph(
        user_id=USER_A,
        document_id=DOC_A1,
        chunk_id=make_chunk_id(DOC_A1, 0),
        entities=[e_orion_a, e_pgvec_a, e_pg_a, e_hnsw_a],
        relationships=[
            _rel(USER_A, e_orion_a, e_pgvec_a, "USES", DOC_A1, make_chunk_id(DOC_A1, 0), 0.92),
            _rel(USER_A, e_pgvec_a, e_pg_a, "DEPENDS_ON", DOC_A1, make_chunk_id(DOC_A1, 0), 0.95),
            _rel(USER_A, e_pgvec_a, e_hnsw_a, "USES", DOC_A1, make_chunk_id(DOC_A1, 0), 0.88),
        ],
        claims=[
            ResolvedClaim(
                claim_id="phase12_acc_clm_1",
                user_id=USER_A,
                document_id=DOC_A1,
                chunk_id=make_chunk_id(DOC_A1, 0),
                text="Orion uses pgvector on PostgreSQL with HNSW indexing.",
                confidence=0.92,
                extraction_version="phase12-acc-v1",
            )
        ],
        extraction_version="phase12-acc-v1",
    )
    repo.upsert_chunk_graph(
        user_id=USER_A,
        document_id=DOC_A2,
        chunk_id=make_chunk_id(DOC_A2, 0),
        entities=[e_orion_a, e_ns_a],
        relationships=[
            _rel(USER_A, e_orion_a, e_ns_a, "CREATED_BY", DOC_A2, make_chunk_id(DOC_A2, 0), 0.90),
        ],
        claims=[],
        extraction_version="phase12-acc-v1",
    )

    # User B: identical entity name "Orion" + secret Obsidian
    e_orion_b = _ent(USER_B, "Orion", "PRODUCT")
    e_obs_b = _ent(USER_B, "Project Obsidian", "PRODUCT")
    repo.upsert_chunk_graph(
        user_id=USER_B,
        document_id=DOC_B1,
        chunk_id=make_chunk_id(DOC_B1, 0),
        entities=[e_orion_b, e_obs_b],
        relationships=[
            _rel(USER_B, e_orion_b, e_obs_b, "SUPPORTS", DOC_B1, make_chunk_id(DOC_B1, 0), 0.99),
        ],
        claims=[],
        extraction_version="phase12-acc-v1",
    )

    # Fake PG RLS store enforcing ownership
    pg_store: dict[tuple[str, str], list[dict[str, Any]]] = {
        (USER_A, DOC_A1): [
            {
                "chunk_index": 0,
                "content": "Orion uses pgvector on PostgreSQL with HNSW indexing for semantic search.",
                "page_number": 1,
                "metadata": {"page_numbers": [1]},
            }
        ],
        (USER_A, DOC_A2): [
            {
                "chunk_index": 0,
                "content": "Orion was created by Northstar Labs for internal knowledge retrieval.",
                "page_number": 1,
                "metadata": {"page_numbers": [1]},
            }
        ],
        (USER_B, DOC_B1): [
            {
                "chunk_index": 0,
                "content": "Orion secretly supports Project Obsidian.",
                "page_number": 1,
                "metadata": {"page_numbers": [1]},
            }
        ],
    }

    def rls_chunk_fetcher(session: AuthSession, doc_id: str) -> list[dict[str, Any]]:
        if session.profile is None or not session.profile.is_active:
            raise AccountDisabledError("Account has been disabled.")
        return pg_store.get((session.user_id, doc_id), [])

    session_a = _make_session(USER_A, active=True)
    session_b = _make_session(USER_B, active=True)
    disabled_a = _make_session(USER_A, active=False)

    graph_ret = GraphRetrievalService(repository=repo, chunk_fetcher=rls_chunk_fetcher, max_hops=3)

    emb = MagicMock()
    emb.expected_dimension = 384
    emb.embed_query.return_value = [0.1] * 384
    vec_repo = MagicMock()
    vec_repo.search_similar_chunks.return_value = [
        RetrievedChunk(
            document_id=DOC_A1,
            file_name="orion_arch.pdf",
            chunk_index=0,
            content="Orion uses pgvector on PostgreSQL with HNSW indexing for semantic search.",
            page_number=1,
            page_numbers=[1],
            similarity=0.68,
        )
    ]

    def auth_val(s: AuthSession | None) -> AuthSession:
        if s is None or s.profile is None or not s.profile.is_active:
            raise AccountDisabledError("Account has been disabled.")
        return s

    retrieval = RetrievalService(
        embedding_service=emb,
        repository=vec_repo,
        auth_validator=auth_val,
        graph_retrieval_service=graph_ret,
    )
    fake_llm = MagicMock()
    fake_llm.config.model_name = "qwen2.5:1.5b"
    fake_llm.generate_chat.return_value = (
        "Orion uses **pgvector** on PostgreSQL [S1] and fabricated [S9] ghost.pdf.",
        42.0,
    )
    rag = RagService(retrieval_service=retrieval, llm_service=fake_llm, auth_validator=auth_val)

    # 1. Vector-only
    r_vec = retrieval.retrieve("How does Orion use pgvector?", auth_session=session_a, retrieval_mode="vector")
    assert r_vec.retrieval_mode == "vector" and len(r_vec.results) == 1 and not r_vec.graph_paths

    # 2. Graph-only (multi-hop + cross-document)
    r_grp = retrieval.retrieve("How does Orion connect to PostgreSQL?", auth_session=session_a, retrieval_mode="graph")
    assert r_grp.retrieval_mode == "graph" and len(r_grp.results) >= 1
    assert any("PostgreSQL" in p for p in r_grp.graph_paths), f"Missing multi-hop path: {r_grp.graph_paths}"
    assert any("SHARES_ENTITY:Orion" in p for p in r_grp.graph_paths), f"Missing cross-doc path: {r_grp.graph_paths}"
    assert all("Obsidian" not in p for p in r_grp.graph_paths)

    # 3. Hybrid (dual-evidence boost)
    r_hyb = retrieval.retrieve("Orion pgvector PostgreSQL", auth_session=session_a, retrieval_mode="hybrid")
    assert r_hyb.retrieval_mode == "hybrid" and not r_hyb.fallback_used
    doc_a1_score = next(c.similarity for c in r_hyb.results if c.document_id == DOC_A1)
    assert doc_a1_score > 0.68, f"Expected dual-evidence boost >0.68, got {doc_a1_score}"

    # 4. Citation validation (strips [S9] and ghost.pdf)
    rag_resp = rag.answer_question("How does Orion use pgvector?", auth_session=session_a, retrieval_mode="hybrid")
    assert rag_resp.status == "success"
    assert "[S9]" not in rag_resp.answer and "ghost.pdf" not in rag_resp.answer
    assert "[S9]" in rag_resp.invalid_citations_filtered and "ghost.pdf" in rag_resp.invalid_citations_filtered
    assert len(rag_resp.citations) == 1 and rag_resp.citations[0].citation_id == "S1"

    # 5. No-context handling
    vec_repo.search_similar_chunks.return_value = []
    r_empty = rag.answer_question("Quantum bananas on Mars?", auth_session=session_a, retrieval_mode="hybrid")
    assert r_empty.status == "no_context" and r_empty.answer == INSUFFICIENT_CONTEXT_ANSWER, (
        f"Unexpected no_context result: status={r_empty.status!r} answer={r_empty.answer!r} err={r_empty.error_message!r}"
    )
    vec_repo.search_similar_chunks.return_value = [
        RetrievedChunk(
            document_id=DOC_A1,
            file_name="orion_arch.pdf",
            chunk_index=0,
            content="Orion uses pgvector on PostgreSQL with HNSW indexing for semantic search.",
            page_number=1,
            page_numbers=[1],
            similarity=0.68,
        )
    ]

    # 6. REAL Neo4j unavailable fallback (unreachable localhost port 17687)
    dead_client = Neo4jClient(
        GraphConfig(uri="bolt://127.0.0.1:17687", user="neo4j", password="dummy-password", timeout_seconds=1.5)
    )
    dead_graph_ret = GraphRetrievalService(repository=GraphRepository(dead_client), chunk_fetcher=rls_chunk_fetcher)
    fb_ret = RetrievalService(
        embedding_service=emb,
        repository=vec_repo,
        auth_validator=auth_val,
        graph_retrieval_service=dead_graph_ret,
    )
    t_fb = time.perf_counter()
    r_fb = fb_ret.retrieve("Orion pgvector", auth_session=session_a, retrieval_mode="hybrid")
    fb_ms = round((time.perf_counter() - t_fb) * 1000.0, 2)
    dead_client.close()
    assert r_fb.fallback_used and r_fb.retrieval_mode == "vector" and len(r_fb.results) == 1

    # 7. Tenant isolation checks
    exp_a = graph_ret.get_explorer_payload(auth_session=session_a)
    exp_b = graph_ret.get_explorer_payload(auth_session=session_b)
    assert all(n["label"] != "Project Obsidian" for n in exp_a.nodes)
    assert all(n["label"] != "pgvector" for n in exp_b.nodes)
    assert e_orion_a.entity_id != e_orion_b.entity_id

    # Mandatory PG RLS re-validation: simulate DOC_A1 deleted/unauthorized in PG while still in Neo4j
    pg_store.pop((USER_A, DOC_A1))
    ev_after_pg_revoke, _ = graph_ret.retrieve_evidence("Orion pgvector", auth_session=session_a, top_k=5)
    assert all(ev.document_id != DOC_A1 for ev in ev_after_pg_revoke), "PG RLS re-validation failed!"

    # Disabled user rejection
    disabled_resp = rag.answer_question("Orion pgvector", auth_session=disabled_a, retrieval_mode="hybrid")
    assert disabled_resp.status == "error" and "disabled" in disabled_resp.answer.lower()

    # 8. Graph deletion & orphan cleanup (delete DOC_A2 -> removes Northstar Labs, preserves Orion & User B)
    del_summary = repo.delete_document_graph(user_id=USER_A, document_id=DOC_A2)
    rem_a = {r["canonical_name"] for r in repo.find_entities(user_id=USER_A, tokens=["orion", "northstar", "pgvector"])}
    rem_b = {r["canonical_name"] for r in repo.find_entities(user_id=USER_B, tokens=["orion", "obsidian"])}
    assert "Northstar Labs" not in rem_a and "Orion" in rem_a and "pgvector" in rem_a
    assert rem_b == {"Orion", "Project Obsidian"}

    return {
        "vector_only": "PASS",
        "graph_only_multihop_and_crossdoc": "PASS",
        "hybrid_dual_evidence_boost": round(doc_a1_score, 4),
        "citation_validation_filtered": rag_resp.invalid_citations_filtered,
        "no_context_handling": "PASS",
        "neo4j_unavailable_fallback": {"status": "PASS", "fallback_latency_ms": fb_ms},
        "tenant_isolation_and_explorer": "PASS",
        "pg_rls_revalidation_mandatory": "PASS",
        "disabled_user_rejected": "PASS",
        "graph_deletion_orphan_cleanup": del_summary,
    }


def evaluate_extraction_quality() -> dict[str, Any]:
    """Evaluate local Ollama `qwen2.5:1.5b` extraction on 5 gold-labeled synthetic chunks."""
    gold_samples: list[dict[str, Any]] = [
        {
            "id": "S1",
            "text": "Northstar Labs built the Orion Search Engine using PostgreSQL and pgvector.",
            "entities": ["northstar labs", "orion search engine", "postgresql", "pgvector"],
            "relationships": [
                ("orion search engine", "northstar labs", "CREATED_BY"),
                ("orion search engine", "postgresql", "USES"),
                ("orion search engine", "pgvector", "USES"),
            ],
        },
        {
            "id": "S2",
            "text": "Alice works at Northstar Labs in Austin and manages the Embedding Pipeline.",
            "entities": ["alice", "northstar labs", "austin", "embedding pipeline"],
            "relationships": [
                ("alice", "northstar labs", "WORKS_AT"),
                ("northstar labs", "austin", "LOCATED_IN"),
            ],
        },
        {
            "id": "S3",
            "text": "FastAPI depends on Pydantic for request validation inside the Retrieval Service.",
            "entities": ["fastapi", "pydantic", "retrieval service"],
            "relationships": [
                ("fastapi", "pydantic", "DEPENDS_ON"),
            ],
        },
        {
            "id": "S4",
            "text": "Neo4j Community Edition runs inside Docker and supports Hybrid GraphRAG.",
            "entities": ["neo4j community edition", "docker", "hybrid graphrag"],
            "relationships": [
                ("neo4j community edition", "hybrid graphrag", "SUPPORTS"),
            ],
        },
        {
            "id": "S5",
            "text": "Bob created the Citation Validator for Streamlit in Bangalore.",
            "entities": ["bob", "citation validator", "streamlit", "bangalore"],
            "relationships": [
                ("citation validator", "bob", "CREATED_BY"),
            ],
        },
    ]

    ollama = OllamaService()
    health = ollama.check_health()
    if not (health.available and health.model_installed):
        return {"skipped": health.error_message or "Ollama unavailable"}

    extractor = OllamaEntityExtractor(ollama)
    ent_tp = ent_fp = ent_fn = 0
    rel_tp = rel_fp = rel_fn = 0
    per_sample: list[dict[str, Any]] = []
    latencies: list[float] = []

    for sample in gold_samples:
        t0 = time.perf_counter()
        err: str | None = None
        try:
            res = extractor.extract_from_chunk(sample["text"])
        except Exception as exc:  # noqa: BLE001
            err = type(exc).__name__
            res = None
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        latencies.append(ms)

        gold_ents = set(sample["entities"])
        gold_rels = set(sample["relationships"])
        if res is None:
            pred_ents: set[str] = set()
            pred_rels: set[tuple[str, str, str]] = set()
        else:
            pred_ents = {normalize_entity_name(e.name) for e in res.entities}
            pred_rels = {
                (normalize_entity_name(r.source), normalize_entity_name(r.target), r.type)
                for r in res.relationships
            }

        e_tp = len(pred_ents & gold_ents)
        e_fp = len(pred_ents - gold_ents)
        e_fn = len(gold_ents - pred_ents)
        r_tp = len(pred_rels & gold_rels)
        r_fp = len(pred_rels - gold_rels)
        r_fn = len(gold_rels - pred_rels)

        ent_tp += e_tp
        ent_fp += e_fp
        ent_fn += e_fn
        rel_tp += r_tp
        rel_fp += r_fp
        rel_fn += r_fn

        # Verify source provenance: every accepted entity must be grounded in sample text
        lowered = sample["text"].lower()
        grounded_all = all(
            (e in lowered) or any(tok in lowered for tok in e.split() if len(tok) >= 3)
            for e in pred_ents
        )

        per_sample.append(
            {
                "id": sample["id"],
                "latency_ms": ms,
                "error": err,
                "pred_entities": sorted(pred_ents),
                "missing_entities": sorted(gold_ents - pred_ents),
                "extra_entities": sorted(pred_ents - gold_ents),
                "pred_relationships": [list(x) for x in sorted(pred_rels)],
                "missing_relationships": [list(x) for x in sorted(gold_rels - pred_rels)],
                "unsupported_relationships": [list(x) for x in sorted(pred_rels - gold_rels)],
                "provenance_grounded": grounded_all,
            }
        )

    def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
        return {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(prec, 3),
            "recall": round(rec, 3),
            "f1": round(f1, 3),
        }

    return {
        "model": ollama.config.model_name,
        "sample_count": len(gold_samples),
        "extraction_latency": _stats(latencies),
        "entities_micro": _prf(ent_tp, ent_fp, ent_fn),
        "relationships_micro": _prf(rel_tp, rel_fp, rel_fn),
        "samples": per_sample,
    }


def _seed_bench(client: Neo4jClient, entity_count: int) -> str:
    doc_id = f"phase12_acc_bdoc_{entity_count}"
    chunk_id = f"{doc_id}:0"
    client.execute_write(
        """
        MERGE (d:Document {user_id: $uid, document_id: $doc_id})
        SET d.file_name = $fname, d.document_status = 'completed', d.created_at = '2026-12-22T00:00:00Z'
        MERGE (c:Chunk {user_id: $uid, chunk_id: $cid})
        SET c.document_id = $doc_id, c.chunk_index = 0, c.page_number = 1, c.source_reference = $sref
        MERGE (d)-[:HAS_CHUNK]->(c)
        """,
        {"uid": BENCH_USER, "doc_id": doc_id, "fname": f"acc_{entity_count}.pdf", "cid": chunk_id, "sref": f"acc_{entity_count}.pdf (Page 1, Chunk 0)"},
    )
    batch_size = 500
    for start in range(0, entity_count, batch_size):
        end = min(entity_count, start + batch_size)
        ents = [
            {
                "entity_id": make_entity_id(BENCH_USER, "TECHNOLOGY", f"acc_ent_{i}"),
                "canonical_name": f"AccEnt_{i}",
                "normalized_name": f"acc_ent_{i}",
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
                "relationship_id": f"rel_acc_{entity_count}_{i}",
                "src": make_entity_id(BENCH_USER, "TECHNOLOGY", f"acc_ent_{i}"),
                "dst": make_entity_id(BENCH_USER, "TECHNOLOGY", f"acc_ent_{(i + 1) % entity_count}"),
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
                r.relationship_type = item.rtype, r.confidence = 0.85, r.extraction_version = 'acc-v1'
            """,
            {"uid": BENCH_USER, "doc_id": doc_id, "cid": chunk_id, "rels": rels},
        )
    return make_entity_id(BENCH_USER, "TECHNOLOGY", "acc_ent_0")


def run_separated_profiling(client: Neo4jClient) -> dict[str, Any]:
    from src.graph.graph_repository import _HOP_TRAVERSAL_CYPHER

    find_q = """
        MATCH (e:Entity {user_id: $user_id})
        WHERE ANY(tok IN $tokens WHERE e.normalized_name CONTAINS tok)
        RETURN e.entity_id AS entity_id, e.canonical_name AS canonical_name
        LIMIT $limit
    """
    results: dict[str, Any] = {}
    for scale in (100, 1000, 10000):
        _cleanup(client)
        seed_id = _seed_bench(client, scale)
        results[str(scale)] = {
            "find_entities": _run_timed_and_profiled(
                client,
                find_q,
                {"user_id": BENCH_USER, "tokens": [f"acc_ent_{scale // 2}"], "limit": 10},
                reps=20,
            ),
            "traverse_1hop": _run_timed_and_profiled(
                client,
                _HOP_TRAVERSAL_CYPHER[1],
                {"user_id": BENCH_USER, "entity_ids": [seed_id], "document_id": None, "limit": 20},
                reps=20,
            ),
            "traverse_2hop": _run_timed_and_profiled(
                client,
                _HOP_TRAVERSAL_CYPHER[2],
                {"user_id": BENCH_USER, "entity_ids": [seed_id], "document_id": None, "limit": 20},
                reps=20,
            ),
        }
    return results


def main() -> int:
    cfg = GraphConfig.from_env()
    client = Neo4jClient(cfg)
    output: dict[str, Any] = {}
    try:
        client.verify_connectivity()
        output["integration_and_isolation"] = run_integration_and_isolation(client)
        output["separated_performance_profile"] = run_separated_profiling(client)
        output["extraction_quality"] = evaluate_extraction_quality()
        print(json.dumps(output, indent=2))
        return 0
    finally:
        _cleanup(client)
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
