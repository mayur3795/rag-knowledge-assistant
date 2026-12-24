# Phase 12 — Entity Extraction Pipeline

Implemented in `src/graph/entity_extractor.py` and `src/graph/entity_resolver.py`.

## 1. Design Goals

- **100% local / ₹0:** Uses existing Ollama `qwen2.5:1.5b`.
- **Zero LLM-generated Cypher:** The LLM emits JSON only; deterministic Python converts validated Pydantic models into parameterized Cypher.
- **Strict grounding:** Every extracted entity must appear in (or have ≥50% token overlap with) the source chunk text.
- **Tenant-safe resolution:** Entity IDs hash `user_id | entity_type | normalized_name`, so identical names across users never merge.

## 2. Allowed Entity Types

`PERSON`, `ORGANIZATION`, `TECHNOLOGY`, `PRODUCT`, `LOCATION`, `CONCEPT`, `PROCESS`, `EVENT`.

Common LLM synonyms (`ORG`/`COMPANY` → `ORGANIZATION`, `TECH`/`FRAMEWORK`/`TOOL` → `TECHNOLOGY`, `CITY`/`COUNTRY`/`PLACE` → `LOCATION`, `WORKFLOW`/`METHOD` → `PROCESS`) are normalized deterministically; any other type is rejected by Pydantic.

## 3. Defensive Controls

| Threat / Failure | Mitigation |
|---|---|
| Prompt injection in PDF/TXT | `sanitize_untrusted_chunk()` + `<chunk>` passive XML boundary |
| Malformed / fenced JSON | `parse_extraction_json()` strips markdown fences; returns empty bundle safely |
| Hallucinated entities | `is_text_grounded_in_chunk()` rejects entities absent from chunk text |
| Ollama timeout / offline | Raises `RuntimeError` caught by `GraphIngestionService`; PG ingestion stays `"completed"` |
| Cross-user collision | `make_entity_id()` prefixes SHA-256 hash with `user_id` |
