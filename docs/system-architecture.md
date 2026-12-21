# System Architecture — Mini Knowledge AI – RAG Assistant

This document presents the runtime architecture and component diagrams for **Mini Knowledge AI – RAG Assistant**.

## A. High-Level System Architecture

```mermaid
flowchart TB
    User["User Browser (Streamlit Client)"] --> UI["Streamlit App (app.py)\nAuth Gate, Upload Tab, Chat Tab, Admin Tab"]

    subgraph LocalRuntime["Local Python 3.12 Runtime (.venv, CPU-Only)"]
        UI --> AuthSvc["AuthService\n(src/services/auth_service.py)"]
        UI --> IngSvc["IngestionService\n(src/services/ingestion_service.py)"]
        UI --> RagSvc["RagService\n(src/services/rag_service.py)"]

        IngSvc --> Ext["DocumentExtractor & TextProcessor"]
        IngSvc --> Chk["ChunkingService (~800 tok, 120 overlap)"]
        IngSvc --> Emb["EmbeddingService\n(all-MiniLM-L6-v2, 384-d CPU)"]
        IngSvc --> DocRepo["DocumentRepository"]

        RagSvc --> Guard["PromptGuard\n(Query & Chunk Sanitizer)"]
        RagSvc --> RetSvc["RetrievalService"]
        RetSvc --> Emb
        RetSvc --> RetRepo["RetrievalRepository"]
        RagSvc --> LLMSvc["OllamaService\n(src/services/llm_service.py)"]

        DocRepo --> Rest["SupabaseRestClient\n(User JWT Bearer Auth)"]
        RetRepo --> Rest
    end

    LLMSvc -->|HTTP localhost:11434| Ollama["Local Ollama Runtime\n(qwen2.5:1.5b CPU)"]
    AuthSvc -->|HTTPS + apikey| SupaAuth["Supabase Auth (/auth/v1/*)"]
    Rest -->|HTTPS + User JWT| PostgREST["Supabase PostgREST (/rest/v1/*)"]
    PostgREST --> PG[("Supabase PostgreSQL + pgvector 0.8.2\nRLS + HNSW Index + SECURITY INVOKER RPCs")]
```

## B. Module Map

| Layer | Modules | Responsibility |
| --- | --- | --- |
| **Presentation** | `app.py` | Session state isolation, TTL remote auth check, tabs (`Ask Questions`, `Upload & Manage Documents`, `Admin Panel`) |
| **Services** | `auth_service.py`, `document_extractor.py`, `text_processor.py`, `chunking_service.py`, `embedding_service.py`, `ingestion_service.py`, `retrieval_service.py`, `prompt_guard.py`, `llm_service.py`, `rag_service.py` | Business logic, validation, local embeddings, prompt-injection defense, grounded RAG orchestration |
| **Repositories** | `supabase_rest.py`, `document_repository.py`, `retrieval_repository.py` | User-JWT PostgREST RPC & table calls, error mapping, batched ingestion & rollback |
| **Cross-Cutting** | `config.py`, `database.py`, `exceptions.py`, `observability.py` | `.env` validation, SSL `psycopg` helper (CLI/migrations), `AppError` taxonomy, redacted logging & health checks |
| **Models** | `models/auth.py`, `models/document.py`, `models/retrieval.py`, `models/rag.py` | Immutable typed dataclasses (`AuthSession`, `DocumentRecord`, `RetrievedChunk`, `RagResponse`, etc.) |
