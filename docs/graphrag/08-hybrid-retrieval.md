# Phase 12 — Hybrid Vector + Graph Retrieval

Implemented in `src/services/retrieval_service.py` and `src/services/rag_service.py`.

## 1. Three Independent Retrieval Strategies

| Strategy | Flag | Behavior | Fallback |
|---|---|---|---|
| **Vector RAG** | `vector` (default) | Existing `pgvector` HNSW cosine similarity | N/A |
| **Graph RAG** | `graph` | Cypher traversal + PG ownership re-validation | Falls back to `vector` if Neo4j is offline |
| **Hybrid GraphRAG** | `hybrid` | Both Vector + Graph, fused & deduplicated | Falls back to `vector` if Neo4j is offline |

## 2. Hybrid Fusion Architecture

```mermaid
flowchart LR
    Q[User Question] --> V[Vector Search<br/>pgvector HNSW]
    Q --> G[Graph Search<br/>Neo4j 1..3 Hops + PG RLS Verify]
    V --> F[Fusion & Dedup<br/>key = document_id, chunk_index]
    G --> F
    F -->|Dual-supported boost +0.08| R[Top-K Ranked Chunks]
    R --> XML["&lt;retrieved_documents&gt; + &lt;graph_relationships&gt;"]
    XML --> LLM[Ollama / Cloud LLM]
    LLM --> CV[Strict Citation Verification]
```

## 3. Grounding & Safety Guarantees

- **Authoritative chunk text always comes from PostgreSQL RLS** — Neo4j never stores full raw chunk payloads and never bypasses RLS.
- Relationship paths injected into `<graph_relationships>` pass through `sanitize_untrusted_chunk()` and HTML escaping.
- Existing `no_context` behavior, fabricated citation stripping, and prompt-injection blocking are preserved identically across all three strategies.
