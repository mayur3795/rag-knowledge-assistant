# Data Flow — Document Ingestion, RAG Query & Error Recovery

This document illustrates the runtime data flows implemented across `src/services/`, `src/repositories/`, and `src/exceptions.py`.

## B. Document Ingestion Flow

```mermaid
flowchart TD
    A["Uploaded File (PDF / TXT)"] --> B["App Size Check & sanitize_filename()"]
    B --> C["validate_uploaded_file()\nExtension, Size <= 10MB, Magic Bytes"]
    C --> D{"Duplicate (file_name, file_size)\nwhen allow_duplicate=False?"}
    D -->|Yes| E["Return IngestionResult(is_duplicate=True)"]
    D -->|No| F["extract_validated_document()\nPyMuPDF In-Memory Stream / UTF-8 Decode\nCaps: <= 200 pages, <= 500k chars"]
    F --> G["clean_extracted_document()\nNormalize newlines & control chars"]
    G --> H["chunk_document()\n<= 800 tokens, 120 overlap\nCaps: <= 2000 chunks, <= 8000 chars"]
    H --> I["EmbeddingService.embed_texts()\nall-MiniLM-L6-v2 CPU (384-d normalized)"]
    I --> J{"Chunks <= 100?"}
    J -->|Yes| K["RPC: ingest_document_with_chunks\n(Single atomic RLS transaction)"]
    J -->|No| L["Batched RPCs:\nbegin_document_ingestion ->\nappend_document_chunks_batch (100/batch) ->\ncomplete_document_ingestion"]
    L -->|Batch failure| M["Best-effort RLS DELETE\n(or cleanup_stale_processing_documents)"]
    K --> N["DocumentRecord (status='completed')"]
    L --> N
```

## C. RAG Query Flow

```mermaid
flowchart TD
    Q["User Question"] --> V["validate_query_text() & AuthSession check"]
    V --> PG1["inspect_user_query()\nBlock prompt override & delimiter spoofing"]
    PG1 -->|Unsafe| R1["Return safe refusal (no_context, 0ms LLM)"]
    PG1 -->|Safe| EMB["EmbeddingService.embed_query()\n384-d CPU vector"]
    EMB --> RET["RPC: match_document_chunks\nHNSW strict_order + RLS auth.uid()\nTop-K=3, threshold >= 0.35"]
    RET --> CHK{"Chunks found?"}
    CHK -->|0 chunks| R2["Short-circuit: INSUFFICIENT_CONTEXT_ANSWER\n(0ms LLM latency)"]
    CHK -->|>= 1 chunk| CTX["_prepare_context()\nsanitize_untrusted_chunk() + html.escape(filename)\n<retrieved_documents> XML budget <= 3600 chars"]
    CTX --> LLM["OllamaService.generate_chat()\nqwen2.5:1.5b @ localhost:11434\ntemp=0.1, num_predict=300"]
    LLM --> LEAK{"contains_system_leakage()?"}
    LEAK -->|Yes| R3["Block output -> INSUFFICIENT_CONTEXT_ANSWER"]
    LEAK -->|No| CITE["_validate_answer_and_citations()\nMap [S#] to real chunks; strip fabricated tags/files"]
    CITE --> OUT["RagResponse(answer, citations, latencies)"]
```

## G. Error Handling and Recovery Flow

```mermaid
flowchart TD
    OP["Upstream Call (Auth / PostgREST / Ollama / Extraction)"] --> ERR{"Exception / HTTP >= 400?"}
    ERR -->|No| OK["Return typed result"]
    ERR -->|Yes| KIND{"Idempotent Read & Transient?\n(Timeout / ConnError / 408,429,502,503,504)"}
    KIND -->|Yes| RETRY["execute_with_retry()\nMax 2 attempts, 0.25s backoff"]
    RETRY -->|Recovers| OK
    RETRY -->|Fails| MAP["Map to AppError Subclass\n(SessionExpiredError, AuthorizationError,\nDatabaseTimeoutError, OllamaUnavailableError, etc.)"]
    KIND -->|No (Mutations / 401 / 403 / 22023)| MAP
    MAP --> LOG["Structured Logger + SensitiveDataFilter\n(correlation_id, op, SQLSTATE; secrets scrubbed)"]
    MAP --> UIACT{"Auth / Disabled Error?"}
    UIACT -->|Yes| WIPE["_reset_user_session_data(clear_auth=True)\nReturn to Sign In screen"]
    UIACT -->|No| SAFE["format_safe_user_error()\nShow safe message without stack trace"]
```
