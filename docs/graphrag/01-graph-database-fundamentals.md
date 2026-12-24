# Phase 12 — Graph Database Fundamentals

## 1. Why Add a Graph Database to Vector RAG?

Vector databases (`pgvector` + HNSW) excel at **semantic similarity**: finding chunks whose text looks similar to a user's question. However, dense vector similarity struggles with:

- **Multi-hop reasoning:** *"Which database engine underpins the indexing extension used by Orion?"* (`Orion -[USES]-> pgvector -[DEPENDS_ON]-> PostgreSQL`)
- **Cross-document entity linking:** Connecting facts split across `company_policy.pdf`, `technical_documentation.pdf`, and `ops_runbook.pdf`.
- **Explicit provenance:** Inspecting *why* two concepts are connected and which exact chunk supports each link.

A **labeled property graph (Neo4j Community Edition)** complements PostgreSQL by storing explicit **nodes** (entities, documents, chunks, claims) and **directed relationships** (typed edges with confidence and provenance).

## 2. Relational (`pgvector`) vs. Property Graph (`Neo4j`)

| Dimension | PostgreSQL + `pgvector` (Source of Truth) | Neo4j Community Edition (Derived Graph) |
|---|---|---|
| Primary strength | Auth, RLS, ACID durability, semantic similarity | Multi-hop traversal, path queries, entity networks |
| Data model | Rows, columns, JSONB, 384-d `vector` | Nodes, labels, directed relationships, properties |
| Multi-tenant enforcement | Native PostgreSQL RLS + `auth.uid()` | Application-enforced `user_id` + PG re-validation |
| Query language | SQL + PostgREST RPC | Parameterized Cypher |
| Failure impact | Core app stops | Graceful fallback to Vector RAG |

## 3. Core Graph Concepts Used in This Project

- **Label:** Category of a node (`:Document`, `:Chunk`, `:Entity`, `:Claim`).
- **Node:** Individual record with key-value properties (e.g., `entity_id`, `user_id`, `canonical_name`).
- **Relationship:** Directed, typed connection (`:HAS_CHUNK`, `:NEXT_CHUNK`, `:MENTIONS`, `:RELATES_TO`, `:SUPPORTED_BY`).
- **Property:** Typed metadata stored on nodes or relationships (e.g., `confidence: 0.92`, `source_chunk_id`).
- **Index-free adjacency:** Each node holds direct pointers to its neighbors, making bounded 1–3 hop traversals fast without repeated SQL joins.

## 4. Overall Hybrid GraphRAG Architecture

```mermaid
flowchart LR
    U[Authenticated User] --> UI[Streamlit UI + Graph Explorer]
    UI --> AUTH[Supabase Auth + 60s TTL Cache]
    UI --> RAG[RagService]
    RAG --> RET[RetrievalService]
    RET --> VEC[pgvector HNSW Search]
    RET --> GRP[GraphRetrievalService]
    GRP --> NEO[(Neo4j Community<br/>127.0.0.1:7687)]
    GRP -->|Ownership re-validation| PG[(Supabase PostgreSQL<br/>RLS Source of Truth)]
    VEC --> FUSE[Evidence Fusion & Dedup]
    PG --> FUSE
    FUSE --> GUARD[Prompt Guard & XML Isolation]
    GUARD --> LLM[Local Ollama qwen2.5:1.5b]
    LLM --> CITE[Citation Validator]
    CITE --> UI
```

## 5. Free-First / ₹0 Stack Note

Neo4j Community Edition runs **locally via Docker** (`neo4j:5.26.2-community`), bound strictly to `127.0.0.1`. There is zero cloud database billing, zero Neo4j Enterprise license cost, and PostgreSQL remains the single authoritative store.
