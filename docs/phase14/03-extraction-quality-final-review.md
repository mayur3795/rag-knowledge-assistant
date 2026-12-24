# Phase 14 — Stage 14.6: Extraction Quality Final Review

No gold labels, scoring rules, or model sizes were changed in Phase 14. The Phase 13 implementation is **retained as-is** because further meaningful relationship F1 gains require a larger model (e.g., 7B–8B quantized) or GPU beyond the current 16 GB CPU-only ₹0 hardware constraint.

## Final Verified Metrics (`tests/fixtures/graphrag_gold_dataset.json`, `n=30`, `qwen2.5:1.5b`)
- **Dataset:** `30` synthetic chunks, `94` expected entities (`8` types), `60` expected relationships (`8` types), including traps (`C27`), prompt injection (`C28`), and no-context (`C29`, `C30`).
- **Entities:** Precision `0.828`, Recall `0.819`, **F1 `0.824` micro / `0.805` macro** (`TP=77, FP=16, FN=17`).
- **Relationships:** Precision `0.388`, Recall `0.317`, **F1 `0.349` micro / `0.289` macro** (`TP=19, FP=30, FN=41`).
- **Provenance Grounding Rate:** **`1.000`** (`100%` grounded in source chunk text).
- **Trap Relationships Accepted:** **`0`**.
- **Unsupported Relationship Rate (strict triple mismatch):** `0.612`.
- **Extraction Latency (CPU-only):** median **`18.34 s`**, P95 **`27.32 s`** (`min 3.18 s`, `max 32.39 s`).

## Decision
Retain existing extractor + deterministic `WORKS_AT`/`LOCATED_IN` domain/range guards. Document larger-model / async-queue upgrade as future work.
