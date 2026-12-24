# Mini Knowledge AI — Project Overview

**Mini Knowledge AI** is a private, multi-user **Hybrid GraphRAG** assistant built strictly on free, open-source, local-first technologies (**₹0 policy**). Users upload PDF or TXT files, embed text locally on CPU (`all-MiniLM-L6-v2`), persist authoritative records inside **Supabase PostgreSQL (`pgvector` HNSW + RLS)**, optionally build a derived **Neo4j Community** knowledge graph using local **Ollama (`qwen2.5:1.5b`)**, and query their documents via **Vector RAG**, **Graph RAG**, or **Hybrid GraphRAG** with verified inline source citations.
