"""Reproducible GraphRAG extraction quality evaluator against 30-chunk gold dataset.

Usage:
  .venv\\Scripts\\python.exe scripts/eval_extraction_quality.py --label baseline
  .venv\\Scripts\\python.exe scripts/eval_extraction_quality.py --label improved --limit 30

Outputs JSON summary with micro & macro Precision/Recall/F1, provenance grounding rate,
unsupported relationship rate, extraction latency median & P95, and saves full report to
docs/phase13/eval_<label>.json (never modifies gold labels!).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.graph.entity_extractor import OllamaEntityExtractor
from src.graph.entity_resolver import normalize_entity_name
from src.services.llm_service import OllamaService

DATASET_PATH = ROOT / "tests" / "fixtures" / "graphrag_gold_dataset.json"


def _stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0, "median_ms": 0.0, "p95_ms": 0.0, "min_ms": 0.0, "max_ms": 0.0}
    ordered = sorted(values)
    n = len(ordered)
    p95_idx = min(n - 1, int(round(0.95 * (n - 1))))
    return {
        "n": n,
        "median_ms": round(statistics.median(ordered), 2),
        "p95_ms": round(ordered[p95_idx], 2),
        "min_ms": round(ordered[0], 2),
        "max_ms": round(ordered[-1], 2),
    }


def _prf(tp: int, fp: int, fn: int) -> dict[str, float | int]:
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="baseline")
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()

    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    chunks = dataset["chunks"][: max(1, min(args.limit, len(dataset["chunks"])))]

    ollama = OllamaService()
    health = ollama.check_health()
    if not (health.available and health.model_installed):
        print(json.dumps({"error": health.error_message or "Ollama unavailable"}))
        return 1

    extractor = OllamaEntityExtractor(ollama)

    ent_tp = ent_fp = ent_fn = 0
    rel_tp = rel_fp = rel_fn = 0
    macro_ent_p: list[float] = []
    macro_ent_r: list[float] = []
    macro_ent_f1: list[float] = []
    macro_rel_p: list[float] = []
    macro_rel_r: list[float] = []
    macro_rel_f1: list[float] = []
    latencies: list[float] = []
    total_pred_ents = 0
    grounded_pred_ents = 0
    total_pred_rels = 0
    trap_hits = 0
    per_chunk: list[dict[str, Any]] = []

    for chunk in chunks:
        text = str(chunk["text"])
        gold_ents = {normalize_entity_name(e["name"]) for e in chunk["entities"]}
        gold_rels = {
            (normalize_entity_name(r["source"]), normalize_entity_name(r["target"]), r["type"])
            for r in chunk["relationships"]
        }
        trap_rels = {
            (normalize_entity_name(r["source"]), normalize_entity_name(r["target"]), r["type"])
            for r in chunk.get("unsupported_relationship_traps", [])
        }

        t0 = time.perf_counter()
        err: str | None = None
        try:
            res = extractor.extract_from_chunk(text)
        except Exception as exc:  # noqa: BLE001
            err = type(exc).__name__
            res = None
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        latencies.append(elapsed_ms)

        if res is None:
            pred_ents: set[str] = set()
            pred_rels: set[tuple[str, str, str]] = set()
        else:
            pred_ents = {normalize_entity_name(e.name) for e in res.entities}
            pred_rels = {
                (normalize_entity_name(r.source), normalize_entity_name(r.target), r.type)
                for r in res.relationships
            }

        lowered = text.lower()
        for pe in pred_ents:
            total_pred_ents += 1
            if (pe in lowered) or any(tok in lowered for tok in pe.split() if len(tok) >= 3):
                grounded_pred_ents += 1

        total_pred_rels += len(pred_rels)
        trap_hits += len(pred_rels & trap_rels)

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

        if gold_ents:
            em = _prf(e_tp, e_fp, e_fn)
            macro_ent_p.append(float(em["precision"]))
            macro_ent_r.append(float(em["recall"]))
            macro_ent_f1.append(float(em["f1"]))
        if gold_rels:
            rm = _prf(r_tp, r_fp, r_fn)
            macro_rel_p.append(float(rm["precision"]))
            macro_rel_r.append(float(rm["recall"]))
            macro_rel_f1.append(float(rm["f1"]))

        per_chunk.append(
            {
                "id": chunk["id"],
                "category": chunk["category"],
                "latency_ms": elapsed_ms,
                "error": err,
                "e_tp": e_tp,
                "e_fp": e_fp,
                "e_fn": e_fn,
                "r_tp": r_tp,
                "r_fp": r_fp,
                "r_fn": r_fn,
                "missing_entities": sorted(gold_ents - pred_ents),
                "extra_entities": sorted(pred_ents - gold_ents),
                "missing_relationships": [list(x) for x in sorted(gold_rels - pred_rels)],
                "extra_relationships": [list(x) for x in sorted(pred_rels - gold_rels)],
            }
        )

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 3) if xs else 0.0

    summary = {
        "label": args.label,
        "model": ollama.config.model_name,
        "chunks_evaluated": len(chunks),
        "gold_entities_total": ent_tp + ent_fn,
        "gold_relationships_total": rel_tp + rel_fn,
        "latency": _stats(latencies),
        "entities_micro": _prf(ent_tp, ent_fp, ent_fn),
        "entities_macro": {
            "precision": _avg(macro_ent_p),
            "recall": _avg(macro_ent_r),
            "f1": _avg(macro_ent_f1),
        },
        "relationships_micro": _prf(rel_tp, rel_fp, rel_fn),
        "relationships_macro": {
            "precision": _avg(macro_rel_p),
            "recall": _avg(macro_rel_r),
            "f1": _avg(macro_rel_f1),
        },
        "provenance_grounding_rate": round(grounded_pred_ents / total_pred_ents, 3) if total_pred_ents else 1.0,
        "unsupported_relationship_rate": round(rel_fp / total_pred_rels, 3) if total_pred_rels else 0.0,
        "trap_relationships_accepted": trap_hits,
        "chunks": per_chunk,
    }

    out_path = ROOT / "docs" / "phase13" / f"eval_{args.label}.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    compact = {k: v for k, v in summary.items() if k != "chunks"}
    print(json.dumps(compact, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
