# RAG Pipeline — Grounding, Chunking, Retrieval & Citation Validation

This document details the end-to-end Retrieval-Augmented Generation (RAG) pipeline implemented across `src/services/` and `src/repositories/`.

## 1. Ingestion & Chunking (`src/services/`)

1. **Validation & Extraction (`document_extractor.py`):**
   - Sanitizes filenames (`sanitize_filename`), checks `.pdf`/`.txt` extension, byte limits (`MAX_UPLOAD_SIZE_MB=10`, `MAX_TXT_SIZE_MB=10`), and binary magic signatures.
   - Extracts PDFs page-by-page in memory (`pymupdf.open(stream=..., filetype="pdf")`, up to `200` pages and `500,000` chars) and decodes TXT strictly as UTF-8 / UTF-8-BOM.
2. **Preprocessing (`text_processor.py`):**
   - Normalizes line endings, removes null/control characters, collapses horizontal whitespace, and preserves paragraphs, code, URLs, and mathematical notation.
3. **Token-Aware Chunking (`chunking_service.py`):**
   - Uses the `all-MiniLM-L6-v2` WordPiece tokenizer (sharing the cached model tokenizer without mutating `model_max_length`) with a deterministic `fallback_token_count` if needed.
   - Default `chunk_size=800` tokens, `chunk_overlap=120` tokens, capped at `2,000` chunks and `8,000` chars per chunk.
   - Preserves `page_number` and `metadata.page_numbers`, `start_page`, `end_page`, and `spans_multiple_pages`.
4. **Local Embeddings (`embedding_service.py`):**
   - Generates L2-normalized `384`-dimensional vectors on CPU (`device="cpu"`, `batch_size=32`) via `sentence-transformers/all-MiniLM-L6-v2` cached in `.cache/models`.
   - Validates every batch for shape, `384` dimension, and finite numeric values.

## 2. Semantic Retrieval (`retrieval_service.py`, `retrieval_repository.py`)

- Validates query text, `top_k` (`1..10`, default `3`), `similarity_threshold` (`0.0..1.0`, default `0.35`), and optional `document_id` UUID filter.
- Calls `public.match_document_chunks` RPC under the user's JWT with `SET LOCAL hnsw.iterative_scan = strict_order` and `SET LOCAL statement_timeout = '10000'`.
- Filters `d.status = 'completed'`, `d.user_id = auth.uid()`, and `(1.0 - cosine_distance) >= similarity_threshold`, deduplicating by `(document_id, chunk_index)`.

## 3. Grounded Generation & Citation Checks (`rag_service.py`, `prompt_guard.py`, `llm_service.py`)

1. **Query Inspection:** Blocks direct prompt-injection or delimiter-spoofing queries before embedding or DB lookup.
2. **No-Context Short-Circuit:** If `0` chunks pass the threshold, returns `"The uploaded documents do not contain sufficient information to answer this question."` with `0.0 ms` LLM latency.
3. **Untrusted Context Isolation:** Sanitizes chunk content via `sanitize_untrusted_chunk()`, escapes `file_name` with `html.escape(..., quote=True)`, enforces `RAG_MAX_CONTEXT_CHARS=3600`, and wraps chunks in `<retrieved_documents><retrieved_chunk source_id="S1" ...>`.
4. **Local Inference (`OllamaService`):** Calls `POST http://localhost:11434/api/chat` (`qwen2.5:1.5b`, `temperature=0.1`, `num_predict=300`, `num_ctx=2048`, `keep_alive=5m`, `timeout=60s`).
5. **Post-Generation Validation:**
   - Rejects answers containing internal markers (`contains_system_leakage`).
   - Maps inline `[S#]` tags strictly to retrieved `source_map` entries, strips fabricated `[S#]` tags and unverified `.pdf`/`.txt` filenames, and returns `INSUFFICIENT_CONTEXT_ANSWER` with `citations=[]` if only fabricated citations were emitted.
