# Phase 7 — Local Ollama LLM Integration & Grounded RAG

This document details the local LLM integration, grounded prompt construction, citation validation, and prompt-injection defenses implemented in Phase 7.

## 1. Cost & Privacy Policy

- **100% Local Inference (₹0 Policy)**: No paid LLM APIs or external hosted inference endpoints are used.
- **Runtime**: Local [Ollama](https://ollama.com) HTTP API (`http://localhost:11434`), keeping both uploaded documents and user questions strictly on the local machine.

## 2. Ollama Installation & Model Setup (Windows, 16 GB RAM CPU-Only)

1. Install Ollama for Windows:
   ```powershell
   winget install -e --id Ollama.Ollama
   ```
   Or download the official Windows installer from `https://ollama.com/download/windows`.
2. Verify installation and start Ollama:
   ```powershell
   ollama --version
   ollama serve
   ```
3. Pull a lightweight CPU-friendly instruction model:
   - **Recommended (`16 GB` RAM CPU)**:
     ```powershell
     ollama pull qwen2.5:1.5b
     ```
     (`~1.0 GB` download, `~1.6–2.0 GB` runtime RAM, strong instruction-following and inline citation adherence.)
   - **Ultra-low-RAM fallback** (if free system RAM is below `1.5 GB`):
     ```powershell
     ollama pull qwen2.5:0.5b
     ```
     (`~400 MB` download; update `OLLAMA_MODEL=qwen2.5:0.5b` in `.env`).

## 3. Configuration Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama server base URL |
| `OLLAMA_MODEL` | `qwen2.5:1.5b` | Installed Ollama model tag |
| `OLLAMA_TIMEOUT_SECONDS` | `60` | Request timeout for CPU generation |
| `OLLAMA_MAX_TOKENS` | `300` | Maximum generated tokens (`num_predict`) |
| `OLLAMA_TEMPERATURE` | `0.1` | Low temperature for factual grounding |
| `OLLAMA_NUM_CTX` | `2048` | Context window size (`num_ctx`) |
| `OLLAMA_KEEP_ALIVE` | `5m` | Model residency window in Ollama |
| `RAG_MAX_CONTEXT_CHARS` | `3600` | Character budget for retrieved context |

## 4. End-to-End RAG Flow

1. **Question Validation & Injection Guard** (`src/services/prompt_guard.py`): Rejects empty queries and blocks direct prompt-override / secret-extraction attempts before hitting the database or LLM.
2. **Semantic Retrieval** (`src/services/retrieval_service.py`): Generates a `384`-d normalized query vector with the cached `all-MiniLM-L6-v2` model and executes an HNSW cosine search (`<=>`) in Supabase.
3. **No-Context Short-Circuit**: If `0` chunks meet `SIMILARITY_THRESHOLD` (`0.35`), the pipeline returns `"The uploaded documents do not contain sufficient information to answer this question."` with `0 ms` LLM latency.
4. **Untrusted Data Isolation**: Retrieved chunks are sanitized (`sanitize_untrusted_chunk`) to strip delimiter spoofing (`</retrieved_chunk>`, `<|im_start|>`, `[INST]`) and neutralize embedded prompt-override directives, then wrapped in `<retrieved_documents>...</retrieved_documents>`.
5. **Local Generation** (`src/services/llm_service.py`): Sends trusted system instructions + untrusted context + user question to `/api/chat`.
6. **Leakage & Citation Validation** (`src/services/rag_service.py`): Checks output against internal markers, maps `[S1]`/`[S2]` tags strictly to retrieved `RetrievedChunk` records, strips unverified `[S#]` tags or invented `.pdf`/`.txt` filenames, and returns verified `SourceCitation` objects.

## 5. Current Verification Status & Known Limitations

- **Verified Ollama Setup on Host**: Ollama `0.40.23` is installed and running on `http://localhost:11434` with `qwen2.5:1.5b` (`986 MB`, ID `65ec06548149`) pulled and verified.
- **Live E2E Verification (`scripts/verify_e2e_rag.py`)**: Verified live against Supabase + Ollama `qwen2.5:1.5b` across PDF (`15.96s` cold / `6.66s–14.9s` LLM), TXT with embedded prompt injection neutralized (`5.20s`), multi-chunk cross-document retrieval (`6.70s`), out-of-scope short-circuit (`1.38s`, `0.0 ms` LLM), and query prompt-injection blocking.
- **Live Generation Requires Local Ollama**: If Ollama is stopped or unavailable, the UI and RAG service cleanly report `Local LLM unavailable` without falling back to external APIs.
- **CPU Inference Latency**: On 16 GB RAM CPU-only hardware, `qwen2.5:1.5b` generates grounded answers in `~4.7–6.7s` (warm) to `~14.9s` (cold/multi-turn); keeping `OLLAMA_MAX_TOKENS=300` and `RAG_MAX_CONTEXT_CHARS=3600` bounds generation time.
- **Regex-Assisted Injection Guard**: Pattern-based sanitization complements structural XML delimiting and system-prompt isolation, though small local models can still vary in instruction adherence on subtle phrasing.
