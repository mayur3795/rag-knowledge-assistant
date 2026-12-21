# Project Overview — Mini Knowledge AI – RAG Assistant

**Mini Knowledge AI – RAG Assistant** is a local-first, multi-user Retrieval-Augmented Generation (RAG) web application built with **Python 3.12**, **Streamlit**, **Supabase PostgreSQL (`pgvector`)**, **`sentence-transformers` (`all-MiniLM-L6-v2`)**, and local **Ollama (`qwen2.5:1.5b`)**.

## 1. Problem Statement

Teams and individuals need to query internal PDF and text documents using natural language without:
- Paying per-token external LLM or embedding API fees.
- Sending private document contents to third-party LLM providers.
- Mixing private documents across different user accounts.

## 2. Solution Highlights

- **Zero Paid APIs (`₹0` Policy):** Embeddings (`all-MiniLM-L6-v2`, 384-d) and LLM inference (`qwen2.5:1.5b` via Ollama) run locally on CPU.
- **Database-Enforced Multi-Tenancy:** Every user signs in via Supabase Auth and executes all document ingestion, listing, deletion, and vector search calls through Supabase PostgREST under their own Bearer JWT (`role = authenticated`) with PostgreSQL Row Level Security (`auth.uid()`).
- **Grounded Citations & Guardrails:** Retrieved chunks are wrapped in XML-escaped `<retrieved_documents>` boundaries, sanitized against single- and multi-line prompt injection, and validated so every cited `[S#]` tag maps to a real retrieved chunk and page reference.
- **Production-Ready Hardening (Phase 9):** Centralized `AppError` hierarchy with bounded idempotent retries, `ResourceLimitsConfig` (binary signature checks, 200-page / 500k-char caps, 100-chunk batched ingestion), composite/HNSW indexes with `hnsw.iterative_scan = strict_order`, secret-redacted structured logging, and stale upload recovery.

## 3. Core Capabilities

| Capability | Implementation |
| --- | --- |
| **Authentication & Roles** | Supabase Auth (`sign_up`, `sign_in`, `sign_out`, token refresh, password reset) + `public.user_profiles` (`user` / `admin`) |
| **Document Ingestion** | In-memory PyMuPDF PDF extraction & UTF-8 TXT decoding, whitespace normalization, ~800-token chunking (120-token overlap), duplicate detection |
| **Vector Search** | `pgvector` HNSW cosine similarity (`vector_cosine_ops`) via `SECURITY INVOKER` `match_document_chunks` RPC |
| **Grounded RAG Chat** | Local Ollama `/api/chat`, `no_context` short-circuit (`0 ms` LLM), inline `[S1]`/`[S2]` citations, fabricated citation rejection |
| **Security & Isolation** | RLS on all 3 public tables, `anon` denied (`401`/`403`/`42501`), self-promotion triggers, disabled-user blocking, `service_role` guard |
