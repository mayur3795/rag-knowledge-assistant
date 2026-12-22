# Phase 12 — Graph Ingestion Pipeline & Safe Deletion

Implemented in `src/graph/graph_ingestion_service.py` and `src/graph/graph_deletion_service.py`.

## 1. Document Ingestion Flow

```mermaid
flowchart TD
    A[PDF / TXT Upload] --> B[File Validation & Sanitization]
    B --> C[Text Extraction & Cleaning]
    C --> D[Chunking]
    D --> E[all-MiniLM-L6-v2 Embeddings]
    E --> F[(PostgreSQL Write<br/>Source of Truth)]
    F --> G{GraphRAG Enabled<br/>& Neo4j Reachable?}
    G -- No --> H[Return completed<br/>graph_status=skipped/failed]
    G -- Yes --> I[Ensure Schema & Upsert Document/Chunks]
    I --> J[Skip Already-Indexed Chunks<br/>Resume Support]
    J --> K[Sequential Ollama Extraction<br/>Max 30 chunks/doc]
    K --> L[Pydantic + Grounding Validation]
    L --> M[Tenant-Scoped Entity Resolution]
    M --> N[(Neo4j Idempotent MERGE)]
    N --> O[Mark chunk.graph_indexed=true]
```

## 2. Failure Isolation & Resume

- PostgreSQL commits **before** any Neo4j or Ollama extraction call runs.
- A Neo4j outage or Ollama timeout marks `IngestionResult.graph_status` as `"failed"` or `"partial"` while keeping `status="completed"` for Vector RAG.
- `get_indexed_chunk_ids()` skips chunks already flagged `graph_indexed = true`, allowing safe idempotent retries without duplicating nodes/relationships.
- Extraction executes **sequentially** (bounded to 30 chunks per document by default) to respect CPU-only 16 GB RAM hardware.

## 3. Document Deletion & Orphan Cleanup

```mermaid
flowchart LR
    U[User Deletes Document] --> PG[(Delete from PostgreSQL<br/>RLS Enforced)]
    PG -- Success --> G1[Delete :RELATES_TO<br/>matching user_id + document_id]
    G1 --> G2[DETACH DELETE :Claim<br/>matching user_id + document_id]
    G2 --> G3[DETACH DELETE :Chunk & :Document<br/>matching user_id + document_id]
    G3 --> G4[Delete Orphan :Entity<br/>0 remaining MENTIONS/RELATES_TO<br/>in same user_id]
    G4 --> DONE[Shared Entities & Other Users Preserved]
```
