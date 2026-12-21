"""Repeatable Phase 11 performance benchmark & EXPLAIN (ANALYZE, BUFFERS) harness.

Modes:
  inspect  - Read-only check of PostgreSQL version, pgvector version, indexes, and row counts.
  explain  - Rolled-back synthetic multi-tenant benchmark (100, 1000, 10000 chunks) measuring
             PostgreSQL server execution time for list_user_documents, duplicate lookup,
             and match_document_chunks (unfiltered & filtered) via EXPLAIN (ANALYZE, BUFFERS).
  micro    - Local CPU microbenchmarks (query embedding cold/warm/cache hit/miss, memory RSS,
             preprocessing, context prep, citation validation).
  api      - Live authenticated PostgREST/Auth/Ollama end-to-end benchmark comparing
             remote auth validation, retrieval, duplicate check, and RAG (cleans up all
             synthetic documents in finally block).

Zero real user documents are modified and zero secrets are printed.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import psutil
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import DEFAULT_ENV_PATH, load_supabase_auth_config
from src.database import close_reusable_connection, db_connection
from src.models.retrieval import RetrievedChunk
from src.repositories.document_repository import DocumentRepository
from src.repositories.retrieval_repository import RetrievalRepository
from src.services.auth_service import AuthService
from src.services.embedding_service import EmbeddingService
from src.services.ingestion_service import IngestionService
from src.services.llm_service import OllamaService
from src.services.prompt_guard import inspect_user_query
from src.services.rag_service import RagService
from src.services.retrieval_service import RetrievalService


def _stats(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    p95_idx = max(0, min(len(ordered) - 1, int(0.95 * len(ordered)) - 1))
    return {
        "n": len(samples),
        "min_ms": round(ordered[0], 4),
        "median_ms": round(statistics.median(ordered), 4),
        "p95_ms": round(ordered[p95_idx], 4),
        "max_ms": round(ordered[-1], 4),
    }


def _vector_literal(vec: np.ndarray) -> str:
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


def _extract_plan_metrics(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    plan_text = "\n".join(str(r[0]) for r in rows)
    exec_ms = None
    plan_ms = None
    shared_hit = 0
    for line in plan_text.splitlines():
        s = line.strip()
        if s.startswith("Execution Time:"):
            exec_ms = float(s.split()[2])
        elif s.startswith("Planning Time:"):
            plan_ms = float(s.split()[2])
        elif "Buffers:" in s and "shared hit=" in s:
            for part in s.split():
                if part.startswith("hit="):
                    try:
                        shared_hit = max(shared_hit, int(part.split("=")[1]))
                    except ValueError:
                        pass
    return {
        "planning_ms": plan_ms,
        "execution_ms": exec_ms,
        "max_shared_hit_blocks": shared_hit,
        "uses_hnsw": "idx_document_chunks_embedding" in plan_text,
        "uses_dedup_idx": "idx_documents_user_dedup" in plan_text,
        "uses_user_status_created_idx": "idx_documents_user_status_created" in plan_text,
        "plan_summary": [line for line in plan_text.splitlines()[:14]],
    }


def run_inspect() -> dict[str, Any]:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version()")
            pg_version = cur.fetchone()[0]
            cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            vec_row = cur.fetchone()
            cur.execute(
                """
                SELECT tablename, indexname, pg_size_pretty(pg_relation_size(indexname::regclass)), indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                ORDER BY tablename, indexname
                """
            )
            indexes = [
                {"table": r[0], "name": r[1], "size": r[2], "def": r[3]}
                for r in cur.fetchall()
            ]
            cur.execute("SELECT COUNT(*) FROM public.documents")
            docs_total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM public.document_chunks")
            chunks_total = cur.fetchone()[0]
            cur.execute(
                """
                SELECT proname, pg_get_function_identity_arguments(oid), prosecdef
                FROM pg_proc
                WHERE pronamespace = 'public'::regnamespace
                ORDER BY proname
                """
            )
            procs = [{"name": r[0], "args": r[1], "security_definer": r[2]} for r in cur.fetchall()]
    return {
        "pg_version": pg_version,
        "pgvector_version": vec_row[0] if vec_row else None,
        "documents_total": docs_total,
        "document_chunks_total": chunks_total,
        "indexes": indexes,
        "functions": procs,
    }


def _seed_synthetic_in_tx(
    cur: Any,
    user_a: str,
    user_b: str,
    total_chunks: int,
    chunks_per_doc: int = 50,
) -> tuple[str, str, str, str]:
    """Insert synthetic multi-tenant data inside caller's rolled-back transaction."""
    rng = np.random.default_rng(42)
    total_docs = max(2, total_chunks // chunks_per_doc)
    half_docs = total_docs // 2

    target_doc_id: str | None = None
    dup_file_name = ""
    dup_file_size = 0

    for u_idx, uid in enumerate((user_a, user_b)):
        doc_count = half_docs if u_idx == 0 else (total_docs - half_docs)
        doc_rows: list[tuple[Any, ...]] = []
        chunk_rows: list[tuple[Any, ...]] = []
        for d_idx in range(doc_count):
            doc_id = str(uuid.uuid4())
            file_name = f"__phase11_bench_{u_idx}_{d_idx:04d}__.pdf"
            file_size = 10000 + d_idx * 100
            if u_idx == 0 and d_idx == doc_count - 1:
                target_doc_id = doc_id
                dup_file_name = file_name
                dup_file_size = file_size
            doc_rows.append((doc_id, uid, file_name, "pdf", file_size, "completed", f"2026-12-01T00:{d_idx // 60:02d}:{d_idx % 60:02d}+00:00"))
            vecs = rng.normal(0, 1, size=(chunks_per_doc, 384)).astype(np.float32)
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            vecs /= np.where(norms == 0, 1.0, norms)
            for c_idx in range(chunks_per_doc):
                chunk_rows.append(
                    (
                        str(uuid.uuid4()),
                        doc_id,
                        c_idx,
                        f"Synthetic benchmark chunk {c_idx} for document {file_name}.",
                        (c_idx % 10) + 1,
                        _vector_literal(vecs[c_idx]),
                        json.dumps({"page_numbers": [(c_idx % 10) + 1]}),
                    )
                )

        with cur.copy(
            "COPY public.documents (id, user_id, file_name, file_type, file_size, status, created_at) FROM STDIN"
        ) as copy_docs:
            for row in doc_rows:
                copy_docs.write_row(row)

        with cur.copy(
            "COPY public.document_chunks (id, document_id, chunk_index, content, page_number, embedding, metadata) FROM STDIN"
        ) as copy_chunks:
            for row in chunk_rows:
                copy_chunks.write_row(row)

    query_vec = rng.normal(0, 1, size=(384,)).astype(np.float32)
    query_vec /= np.linalg.norm(query_vec)
    assert target_doc_id is not None
    return target_doc_id, dup_file_name, str(dup_file_size), _vector_literal(query_vec)


def run_explain(scales: list[int], *, use_new_list_cte: bool = False, dump_plans: bool = False) -> dict[str, Any]:
    results: dict[str, Any] = {}
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id::text FROM public.user_profiles WHERE is_active = true ORDER BY created_at LIMIT 2")
            profile_ids = [r[0] for r in cur.fetchall()]
    if len(profile_ids) < 2:
        raise RuntimeError("Need at least 2 active user profiles for multi-tenant rolled-back benchmark.")
    user_a, user_b = profile_ids[0], profile_ids[1]

    for total_chunks in scales:
        with db_connection() as conn:
            conn.autocommit = False
            try:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '60000'")
                    target_doc_id, dup_name, dup_size, q_lit = _seed_synthetic_in_tx(
                        cur, user_a, user_b, total_chunks
                    )
                    cur.execute("ANALYZE public.documents")
                    cur.execute("ANALYZE public.document_chunks")

                    # Switch into authenticated JWT claims context for User A (strict RLS active).
                    cur.execute("SET LOCAL ROLE authenticated")
                    cur.execute(
                        "SELECT set_config('request.jwt.claims', %s, true)",
                        (json.dumps({"sub": user_a, "role": "authenticated"}),),
                    )
                    cur.execute("SET LOCAL hnsw.iterative_scan = strict_order")

                    # 1. list_user_documents SQL (actual DB function)
                    cur.execute(
                        "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.list_user_documents(50, 0)"
                    )
                    list_rpc_plan = _extract_plan_metrics(cur.fetchall())

                    # Measure inner SQL directly (since plpgsql hides inner plan inside Function Scan)
                    if use_new_list_cte:
                        list_sql = """
                        EXPLAIN (ANALYZE, BUFFERS)
                        WITH paged_docs AS (
                            SELECT d.id, d.user_id, d.file_name, d.file_type, d.file_size, d.status, d.created_at
                            FROM public.documents d
                            WHERE d.user_id = auth.uid()
                            ORDER BY d.created_at DESC, d.id DESC
                            LIMIT 50 OFFSET 0
                        ),
                        chunk_counts AS (
                            SELECT c.document_id, COUNT(*)::integer AS chunk_count
                            FROM public.document_chunks c
                            WHERE c.document_id IN (SELECT pd.id FROM paged_docs pd)
                            GROUP BY c.document_id
                        )
                        SELECT pd.id, pd.user_id, pd.file_name, pd.file_type, pd.file_size, pd.status, pd.created_at,
                               COALESCE(cc.chunk_count, 0)::integer AS chunk_count
                        FROM paged_docs pd
                        LEFT JOIN chunk_counts cc ON cc.document_id = pd.id
                        ORDER BY pd.created_at DESC, pd.id DESC
                        """
                    else:
                        list_sql = """
                        EXPLAIN (ANALYZE, BUFFERS)
                        SELECT d.id, d.user_id, d.file_name, d.file_type, d.file_size, d.status, d.created_at,
                               COUNT(c.id)::integer AS chunk_count
                        FROM public.documents d
                        LEFT JOIN public.document_chunks c ON c.document_id = d.id
                        WHERE d.user_id = auth.uid()
                        GROUP BY d.id
                        ORDER BY d.created_at DESC
                        LIMIT 50 OFFSET 0
                        """
                    cur.execute(list_sql)
                    list_rows = cur.fetchall()
                    list_inner_plan = _extract_plan_metrics(list_rows)
                    if dump_plans:
                        print(f"=== LIST PLAN ({total_chunks} chunks) ===")
                        for lr in list_rows:
                            print(lr[0])

                    # 2. Targeted duplicate lookup query
                    cur.execute(
                        """
                        EXPLAIN (ANALYZE, BUFFERS)
                        SELECT id, file_name, file_type, file_size, status, created_at
                        FROM public.documents
                        WHERE file_name = %s
                          AND file_size = %s
                          AND status = 'completed'
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (dup_name, int(dup_size)),
                    )
                    dedup_plan = _extract_plan_metrics(cur.fetchall())

                    # 3. Unfiltered match_document_chunks SQL (inner CTE + late row lookup comparison)
                    cur.execute(
                        """
                        EXPLAIN (ANALYZE, BUFFERS)
                        WITH user_candidates AS (
                            SELECT dc.id, dc.document_id, (dc.embedding <=> %s::vector(384))::double precision AS cosine_distance
                            FROM public.document_chunks dc
                            ORDER BY dc.embedding <=> %s::vector(384) ASC
                            LIMIT 9
                        )
                        SELECT d.id, d.file_name, dc.chunk_index, dc.content, dc.page_number, dc.metadata, uc.cosine_distance
                        FROM user_candidates uc
                        JOIN public.document_chunks dc ON dc.id = uc.id
                        JOIN public.documents d ON d.id = uc.document_id
                        WHERE d.status = 'completed' AND d.user_id = auth.uid()
                          AND (1.0 - uc.cosine_distance) >= 0.0
                        ORDER BY uc.cosine_distance ASC
                        LIMIT 3
                        """,
                        (q_lit, q_lit),
                    )
                    unfiltered_late_plan = _extract_plan_metrics(cur.fetchall())

                    # 4. Unfiltered actual RPC call
                    cur.execute(
                        "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.match_document_chunks(%s::vector(384), 3, 0.0, NULL)",
                        (q_lit,),
                    )
                    unfiltered_rpc_plan = _extract_plan_metrics(cur.fetchall())

                    # 5. Filtered by single document_id (split branch vs OR predicate)
                    cur.execute(
                        """
                        EXPLAIN (ANALYZE, BUFFERS)
                        WITH user_candidates AS (
                            SELECT dc.id, dc.document_id, (dc.embedding <=> %s::vector(384))::double precision AS cosine_distance
                            FROM public.document_chunks dc
                            WHERE dc.document_id = %s::uuid
                            ORDER BY dc.embedding <=> %s::vector(384) ASC
                            LIMIT 9
                        )
                        SELECT d.id, d.file_name, dc.chunk_index, dc.content, dc.page_number, dc.metadata, uc.cosine_distance
                        FROM user_candidates uc
                        JOIN public.document_chunks dc ON dc.id = uc.id
                        JOIN public.documents d ON d.id = uc.document_id
                        WHERE d.status = 'completed' AND d.user_id = auth.uid()
                          AND (1.0 - uc.cosine_distance) >= 0.0
                        ORDER BY uc.cosine_distance ASC
                        LIMIT 3
                        """,
                        (q_lit, target_doc_id, q_lit),
                    )
                    filtered_split_plan = _extract_plan_metrics(cur.fetchall())

                    # Actual filtered RPC call
                    cur.execute(
                        "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.match_document_chunks(%s::vector(384), 3, 0.0, %s::uuid)",
                        (q_lit, target_doc_id),
                    )
                    filtered_rpc_plan = _extract_plan_metrics(cur.fetchall())

                    results[f"{total_chunks}_chunks"] = {
                        "list_user_documents_rpc_exec_ms": list_rpc_plan["execution_ms"],
                        "list_user_documents_inner_exec_ms": list_inner_plan["execution_ms"],
                        "list_uses_composite_idx": list_inner_plan["uses_user_status_created_idx"],
                        "dedup_lookup_exec_ms": dedup_plan["execution_ms"],
                        "dedup_uses_dedup_idx": dedup_plan["uses_dedup_idx"],
                        "unfiltered_rpc_exec_ms": unfiltered_rpc_plan["execution_ms"],
                        "unfiltered_late_exec_ms": unfiltered_late_plan["execution_ms"],
                        "unfiltered_uses_hnsw": unfiltered_late_plan["uses_hnsw"],
                        "unfiltered_shared_hits": unfiltered_late_plan["max_shared_hit_blocks"],
                        "filtered_rpc_exec_ms": filtered_rpc_plan["execution_ms"],
                        "filtered_split_exec_ms": filtered_split_plan["execution_ms"],
                        "filtered_split_uses_hnsw": filtered_split_plan["uses_hnsw"],
                    }
            finally:
                # ALWAYS roll back synthetic benchmark rows.
                conn.rollback()
    return results


def run_micro() -> dict[str, Any]:
    proc = psutil.Process(os.getpid())
    rss_start = proc.memory_info().rss / (1024 * 1024)

    # Preprocessing benchmark
    pre_samples: list[float] = []
    for _ in range(200):
        t0 = time.perf_counter()
        inspect_user_query("How does Northstar Labs handle remote work policies?")
        pre_samples.append((time.perf_counter() - t0) * 1000.0)

    # Embedding cold + warm + cache benchmarks
    emb = EmbeddingService()
    t0 = time.perf_counter()
    emb.embed_query("Cold model init query for Phase 11 benchmark")
    cold_ms = (time.perf_counter() - t0) * 1000.0
    rss_after_load = proc.memory_info().rss / (1024 * 1024)

    # Distinct queries (cache misses)
    distinct_samples: list[float] = []
    for i in range(20):
        q = f"Explain semantic vector search indexing concept number {i} with cosine distance."
        ts = time.perf_counter()
        emb.embed_query(q)
        distinct_samples.append((time.perf_counter() - ts) * 1000.0)

    # Repeated identical query (measures cache hit if enabled, warm compute if disabled)
    repeat_q = "How does HNSW retrieval enforce multi-tenant isolation?"
    emb.embed_query(repeat_q)
    repeat_samples: list[float] = []
    for _ in range(100):
        ts = time.perf_counter()
        emb.embed_query(repeat_q)
        repeat_samples.append((time.perf_counter() - ts) * 1000.0)

    # Context prep + citation validation microbenchmarks
    rag = RagService(retrieval_service=None, llm_service=None)  # type: ignore[arg-type]
    sample_chunks = [
        RetrievedChunk(
            document_id=str(uuid.uuid4()),
            file_name=f"doc_{i}.pdf",
            chunk_index=i,
            content="PostgreSQL pgvector uses HNSW indexes for fast approximate nearest neighbor search. " * 6,
            page_number=i + 1,
            page_numbers=[i + 1],
            similarity=0.85 - i * 0.05,
            metadata={"page_numbers": [i + 1]},
        )
        for i in range(3)
    ]
    ctx_samples: list[float] = []
    for _ in range(200):
        ts = time.perf_counter()
        _, smap, _ = rag._prepare_context(sample_chunks)
        ctx_samples.append((time.perf_counter() - ts) * 1000.0)

    cite_samples: list[float] = []
    for _ in range(200):
        ts = time.perf_counter()
        rag._validate_answer_and_citations(
            "PostgreSQL pgvector uses HNSW indexes [S1] with cosine distance [S2].",
            smap,
        )
        cite_samples.append((time.perf_counter() - ts) * 1000.0)

    cache_info = emb.get_query_cache_info() if hasattr(emb, "get_query_cache_info") else None
    return {
        "rss_mb": {
            "start": round(rss_start, 2),
            "after_model_load": round(rss_after_load, 2),
            "end": round(proc.memory_info().rss / (1024 * 1024), 2),
        },
        "preprocessing": _stats(pre_samples),
        "embedding_cold_ms": round(cold_ms, 2),
        "embedding_distinct_warm": _stats(distinct_samples),
        "embedding_repeated_query": _stats(repeat_samples),
        "context_prep": _stats(ctx_samples),
        "citation_validation": _stats(cite_samples),
        "query_cache_info": cache_info,
    }


def run_api() -> dict[str, Any]:
    load_dotenv(dotenv_path=DEFAULT_ENV_PATH, override=False)
    auth_cfg = load_supabase_auth_config()
    email_a = os.getenv("TEST_USER_A_EMAIL", "").strip()
    pw_a = os.getenv("TEST_USER_A_PASSWORD", "")
    if not (email_a and pw_a):
        raise RuntimeError("TEST_USER_A_EMAIL / TEST_USER_A_PASSWORD missing in .env")

    auth = AuthService(auth_cfg)
    emb = EmbeddingService()
    emb.embed_query("warmup")
    sess_a = auth.sign_in(email_a, pw_a)
    doc_repo = DocumentRepository()
    ret_repo = RetrievalRepository()
    ingestion = IngestionService(embedding_service=emb, repository=doc_repo, auth_service=auth)
    retrieval = RetrievalService(embedding_service=emb, repository=ret_repo, auth_service=auth)
    llm = OllamaService()
    rag = RagService(retrieval_service=retrieval, llm_service=llm, auth_service=auth)

    tag = uuid.uuid4().hex[:8]
    fname = f"__phase11_api_{tag}__.txt"
    content = (
        b"Phase 11 API benchmark document for Meridian Vector Platform.\n"
        b"Meridian supports 384-dimensional local CPU embeddings with PostgreSQL pgvector HNSW.\n"
        b"All retrieval operations enforce strict Row Level Security per authenticated user."
    )
    created_id: str | None = None
    try:
        # Remote auth validation timing
        val_samples: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            auth.validate_session(sess_a, verify_remote=True)
            val_samples.append((time.perf_counter() - t0) * 1000.0)

        # Ingest synthetic doc
        res = ingestion.ingest_document(fname, content, auth_session=sess_a, allow_duplicate=True)
        assert res.document_id and res.status == "completed", res
        created_id = res.document_id

        # Duplicate detection timing
        dup_samples: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            found = doc_repo.find_completed_document(sess_a, fname, len(content))
            dup_samples.append((time.perf_counter() - t0) * 1000.0)
            assert found is not None and found.id == created_id

        # PostgREST raw match_document_chunks timing (no validate_session)
        q_vec = emb.embed_query("What embeddings does Meridian Vector Platform use?")
        rpc_samples: list[float] = []
        for _ in range(8):
            t0 = time.perf_counter()
            chunks = ret_repo.search_similar_chunks(sess_a, q_vec, top_k=3, similarity_threshold=0.35)
            rpc_samples.append((time.perf_counter() - t0) * 1000.0)
            assert chunks

        # Full RetrievalService.retrieve() with default verify_remote
        ret_default_samples: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            r = retrieval.retrieve(
                "What embeddings does Meridian Vector Platform use?",
                auth_session=sess_a,
                top_k=3,
                similarity_threshold=0.35,
            )
            ret_default_samples.append((time.perf_counter() - t0) * 1000.0)
            assert r.has_results

        # Full RetrievalService.retrieve() with skip_remote_auth_verify (if supported)
        ret_fast_samples: list[float] = []
        if "verify_remote" in retrieval.retrieve.__code__.co_varnames:
            for _ in range(5):
                t0 = time.perf_counter()
                r = retrieval.retrieve(
                    "What embeddings does Meridian Vector Platform use?",
                    auth_session=sess_a,
                    top_k=3,
                    similarity_threshold=0.35,
                    verify_remote=False,  # type: ignore[call-arg]
                )
                ret_fast_samples.append((time.perf_counter() - t0) * 1000.0)
                assert r.has_results

        # Complete RAG response (warm Ollama if available)
        health = llm.check_health()
        rag_result: dict[str, Any] = {"ollama_available": health.available}
        if health.available and health.model_installed:
            kwargs: dict[str, Any] = {"auth_session": sess_a}
            if "verify_remote" in rag.answer_question.__code__.co_varnames:
                kwargs["verify_remote"] = False
            rag_resp = rag.answer_question(
                "What embeddings does Meridian Vector Platform use?",
                **kwargs,
            )
            rag_result.update(
                {
                    "status": rag_resp.status,
                    "retrieval_ms": rag_resp.retrieval_latency_ms,
                    "llm_ms": rag_resp.llm_latency_ms,
                    "total_ms": rag_resp.total_latency_ms,
                    "citations": len(rag_resp.citations),
                }
            )

        return {
            "auth_validate_remote": _stats(val_samples),
            "find_completed_document": _stats(dup_samples),
            "postgrest_match_chunks_only": _stats(rpc_samples),
            "retrieval_service_default": _stats(ret_default_samples),
            "retrieval_service_ttl_reused": _stats(ret_fast_samples) if ret_fast_samples else None,
            "rag_complete": rag_result,
        }
    finally:
        if created_id:
            ingestion.delete_user_document(sess_a, created_id)
        auth.sign_out(sess_a)


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 11 Benchmark Harness")
    parser.add_argument("--mode", choices=["inspect", "explain", "micro", "api"], required=True)
    parser.add_argument("--scales", default="100,1000,10000")
    parser.add_argument("--use-new-list-cte", action="store_true")
    parser.add_argument("--dump-plans", action="store_true")
    args = parser.parse_args()

    try:
        if args.mode == "inspect":
            out = run_inspect()
        elif args.mode == "explain":
            scales = [int(x.strip()) for x in args.scales.split(",") if x.strip()]
            out = run_explain(scales, use_new_list_cte=args.use_new_list_cte, dump_plans=args.dump_plans)
        elif args.mode == "micro":
            out = run_micro()
        else:
            out = run_api()
        print(json.dumps(out, indent=2))
        return 0
    finally:
        close_reusable_connection()


if __name__ == "__main__":
    raise SystemExit(main())
