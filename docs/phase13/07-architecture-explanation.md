# Phase 13 — Architecture Explanation (Plain-English Portfolio Guide)

## 1. Core Concepts Explained Simply

- **What is RAG (Retrieval-Augmented Generation)?** Instead of asking an LLM to guess from memory, the app first searches *your own uploaded documents* for relevant passages, hands those passages to the LLM inside strict XML tags, and verifies that every citation (`[S1]`, `[S2]`) came from a retrieved chunk.
- **What is GraphRAG?** Plain vector search matches *similar wording*, which can miss multi-step connections across documents. GraphRAG adds a **knowledge graph** storing entities (`Orion`, `pgvector`, `PostgreSQL`) and explicit directed relationships (`USES`, `DEPENDS_ON`, `CREATED_BY`) so the app can follow chains across chunks and files.
- **Why PostgreSQL + `pgvector`?** PostgreSQL is our **single source of truth**: ACID durability, Supabase Auth integration, Row Level Security (`auth.uid()`), HNSW cosine similarity (`vector(384)`), and zero extra database cost.
- **Why Neo4j Community Edition?** A derived, optional property graph running locally in Docker (`127.0.0.1:7687`) with index-free adjacency for bounded 1–3 hop Cypher traversals.
- **Why Ollama (`qwen2.5:1.5b`)?** 100% local, ₹0 cost, private CPU inference — uploaded documents never have to leave your machine.

## 2. End-to-End Ingestion & Retrieval Diagram

```mermaid
flowchart TB
    subgraph Ingestion ["Document Ingestion (PG First, Graph Non-Blocking)"]
        UP[PDF / TXT Upload] --> VAL[Validate Type, Size & Magic Bytes]
        VAL --> EXT[PyMuPDF / UTF-8 Text Extraction]
        EXT --> CHK[Overlapping Chunking ~800 tokens]
        CHK --> EMB[all-MiniLM-L6-v2<br/>384-d CPU Embeddings]
        EMB --> PG[(Supabase PostgreSQL<br/>RLS Source of Truth)]
        PG --> OL[Ollama qwen2.5:1.5b<br/>JSON Extraction]
        OL --> PYD[Pydantic + Grounding Validation]
        PYD --> RES[Tenant-Scoped SHA-256 Entity Resolution]
        RES --> NEO[(Neo4j Community<br/>Derived Graph)]
    end
```

```mermaid
flowchart LR
    Q[User Question] --> AUTH[Auth + 60s TTL + Disabled-User Block]
    AUTH --> MODE{Retrieval Mode}
    MODE -- vector --> VEC[pgvector HNSW Top-K]
    MODE -- graph --> GRP[Parameterized Cypher 1..3 Hops]
    MODE -- hybrid --> BOTH[Vector + Graph]
    GRP --> RLS[PostgreSQL RLS Re-Validation]
    BOTH --> VEC
    BOTH --> GRP
    VEC --> FUSE[Evidence Fusion & Dedup<br/>+0.08 Dual Boost]
    RLS --> FUSE
    FUSE --> GUARD[Prompt Guard + XML Boundaries]
    GUARD --> LLM[Local Ollama qwen2.5:1.5b]
    LLM --> CITE[Strict Citation Verification]
    CITE --> UI[Answer + Sources + Graph Evidence]
```

## 3. Step-by-Step Pipeline Walkthrough

1. **Chunking:** Splits cleaned pages into overlapping token windows preserving `page_number` and `chunk_index` so citations map back to exact lines.
2. **Embeddings:** Local `all-MiniLM-L6-v2` produces unit-normalized 384-dimensional vectors; Phase 11's bounded LRU cache (`256` entries) drops repeated query embedding time from `~9.6 ms` to `0.003 ms`.
3. **Entity & Relationship Extraction:** Sanitized chunk text inside `<chunk>` XML is passed to `qwen2.5:1.5b`, returning strict JSON (never Cypher). Pydantic validates enums/types; Python grounding rejects anything not supported by the chunk text.
4. **Graph Indexing:** Sequential, resumable, idempotent `MERGE` operations write `:Document`, `:Chunk`, `:Entity`, and `:Claim` nodes under `user_id`. A Neo4j outage never breaks PostgreSQL ingestion.
5. **Hybrid Retrieval & Evidence Fusion:** Combines `pgvector` HNSW results with Cypher 1–3 hop traversals and cross-document bridges (`SHARES_ENTITY`), deduplicates by `(document_id, chunk_index)`, and boosts dual-supported chunks by `+0.08`.
6. **Citation Validation:** Strips any `[S#]` tag or filename not present in the retrieved source map. If no grounded context exists, returns `INSUFFICIENT_CONTEXT_ANSWER` without invoking the LLM.
7. **Tenant Isolation & RLS:** Every Neo4j node/relationship carries `user_id`, entity IDs hash `user_id | type | normalized_name`, all Cypher queries filter strictly by `$user_id`, and **every graph hit is re-validated against PostgreSQL RLS** using the caller's JWT before returning chunk text.
8. **Neo4j Outage Fallback:** If Neo4j is stopped or unreachable (including on Streamlit Community Cloud), `RetrievalService` logs a warning, sets `fallback_used=True`, and seamlessly serves authenticated Vector RAG.
