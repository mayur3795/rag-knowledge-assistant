# Phase 13 — Stage 13.3: GraphRAG Extraction Quality Report

## 1. Gold-Labeled Evaluation Dataset (`tests/fixtures/graphrag_gold_dataset.json`)
- **Size:** **`30` synthetic chunks**, **`94` expected entities** (across all `8` entity types), **`60` expected relationships** (across all `8` relationship types).
  *(Note: Prompt target was 100 expected entities; the committed fixture contains `94` gold entities and was kept strictly unmodified across both baseline and improved runs for an exact apples-to-apples comparison.)*
- **Categories covered:** architecture, team, backend, GraphRAG, cross-document refs, ambiguous names (`Mercury Analytics` vs `Mercury Probe`), duplicate mentions, unsupported-relationship traps (`C27`), prompt-injection (`C28`), and no-context filler (`C29`, `C30`).
- **Model & Hardware:** Local Ollama `qwen2.5:1.5b` (`986 MB`), Windows CPU-only, `16 GB RAM`.

## 2. Root Causes Identified in Baseline (`docs/phase13/eval_baseline.json`)
1. **Prompt under-extraction:** Zero few-shot examples + 1-entity JSON template caused `qwen2.5:1.5b` to emit ~1 entity per chunk (`0.372` recall).
2. **`WORKS_AT` bias:** Listed first with no domain/range definitions, causing nonsense edges like `docker -[WORKS_AT]-> neo4j` and `prometheus -[WORKS_AT]-> fastapi`.
3. **Token cap:** Default `OllamaConfig.max_tokens=300` risked truncating multi-entity JSON arrays.
4. **Minor JSON syntax quirks:** No trailing-comma repair before `json.loads()`.

## 3. Improvements Implemented (No Gold-Dataset Leakage)
- [src/graph/entity_extractor.py](file:///d:/Mayur%20Bhagat/workspace/llm/rag-knowledge-assistant/src/graph/entity_extractor.py):
  - Explicit semantic definitions & direction rules for all 8 relationship types.
  - Independent 1-shot example (*Maya / Acme Robotics / Tokyo / Apollo Rover / ROS2*) demonstrating 5 entities and 4 directed relationships.
  - Scoped extraction `max_tokens=640` (without changing global RAG chat `max_tokens=300`).
  - Safe trailing-comma JSON repair before Pydantic + grounding validation.
- [src/graph/relationship_extractor.py](file:///d:/Mayur%20Bhagat/workspace/llm/rag-knowledge-assistant/src/graph/relationship_extractor.py):
  - Deterministic domain/range guards (`WORKS_AT`: `PERSON -> ORGANIZATION` only; `LOCATED_IN`: `-> LOCATION` only).

## 4. Before vs. After Results (`n=30`, Exact Same Gold Dataset)

| Metric | Baseline (`eval_baseline.json`) | Improved (`eval_improved.json`) | Delta |
|---|---|---|---|
| **Entity Precision (micro)** | `0.921` (`TP=35, FP=3`) | **`0.828`** (`TP=77, FP=16`) | `-0.093` |
| **Entity Recall (micro)** | `0.372` (`FN=59`) | **`0.819`** (`FN=17`) | **`+0.447` (+120%)** |
| **Entity F1 (micro)** | `0.530` | **`0.824`** | **`+0.294` (+55.5%)** |
| **Entity F1 (macro)** | `0.493` | **`0.805`** | **`+0.312` (+63.3%)** |
| **Relationship Precision (micro)** | `0.125` (`TP=1, FP=7`) | **`0.388`** (`TP=19, FP=30`) | **`+0.263` (3.1×)** |
| **Relationship Recall (micro)** | `0.017` (`FN=59`) | **`0.317`** (`FN=41`) | **`+0.300` (18.6×)** |
| **Relationship F1 (micro)** | `0.029` | **`0.349`** | **`+0.320` (12.0×)** |
| **Relationship F1 (macro)** | `0.018` | **`0.289`** | **`+0.271` (16.1×)** |
| **Provenance Grounding Rate** | `1.000` | **`1.000`** | Preserved `100%` |
| **Trap Relationships Accepted** | `0` | **`0`** | Preserved `0` |
| **Unsupported Relationship Rate** | `0.875` | **`0.612`** | **`-0.263`** |
| **Extraction Latency (median / P95)** | `9,292.82` / `15,136.59 ms` | **`18,344.72` / `27,324.96 ms`** | `+9.05 s` med (trade-off for richer JSON) |

## 5. Honest Interpretation
- Entity extraction on CPU-only `qwen2.5:1.5b` crossed **`0.824` F1** with **`100%` provenance grounding**.
- Relationship extraction jumped **12× in F1** (`0.029` → `0.349`, `TP: 1 → 19`) and **zero trap relationships** were accepted, though `61.2%` of predicted edges still differed from the exact gold triple label/direction — reflecting a realistic ceiling for a 1.5B parameter CPU-only model.
- Higher latency (`18.34 s` median vs `9.29 s`) reinforces keeping graph indexing **non-blocking, sequential, resumable, and bounded**.
