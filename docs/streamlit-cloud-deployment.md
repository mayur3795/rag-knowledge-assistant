# Free Portfolio Deployment Guide (Streamlit Community Cloud)

This guide deploys **Mini Knowledge AI – RAG Assistant** publicly for **₹0 / $0** using:
- **Hosting:** [Streamlit Community Cloud](https://share.streamlit.io) (free tier, auto-deploys from GitHub `main`)
- **Database, Auth & Vector Search:** Your existing **Supabase Free** project (`PostgreSQL 17.12` + `pgvector` + RLS)
- **Embeddings:** Local CPU `sentence-transformers/all-MiniLM-L6-v2` (runs inside Streamlit Cloud)
- **LLM (free tier for cloud demo):** **Groq** (`llama-3.1-8b-instant`) or **Google Gemini** (`gemini-2.0-flash`) — local **Ollama** (`qwen2.5:1.5b`) remains the default when running on your machine (`LLM_PROVIDER=ollama`)

---

## Step 1: Push Your Code to GitHub

Commit and push your latest changes (`Phase 11` + `.streamlit/config.toml` + cloud LLM adapter) to `https://github.com/mayur3795/rag-knowledge-assistant` (`main`).

> [!IMPORTANT]
> Never commit `.env` or `.streamlit/secrets.toml`. Both are excluded in `.gitignore`.

## Step 2: Get a Free LLM API Key (No Credit Card Needed)

Choose **one**:
- **Option A — Groq (Recommended, fastest):** Sign in at [console.groq.com](https://console.groq.com) → **API Keys** → **Create API Key** (`GROQ_API_KEY`).
- **Option B — Google AI Studio (Gemini):** Sign in at [aistudio.google.com](https://aistudio.google.com) → **Get API Key** (`GEMINI_API_KEY`).

## Step 3: Deploy on Streamlit Community Cloud

1. Go to [share.streamlit.io](https://share.streamlit.io) and sign in with your GitHub account.
2. Click **Create app** → **Yup, I have an app**.
3. Select:
   - **Repository:** `mayur3795/rag-knowledge-assistant`
   - **Branch:** `main`
   - **Main file path:** `app.py`
4. Open **Advanced settings**:
   - **Python version:** `3.12`
   - Paste the TOML block below into **Secrets** (replace placeholders with your real values):

```toml
APP_ENV = "production"
LOG_LEVEL = "INFO"

# Supabase Auth & PostgREST ONLY (NEVER add SUPABASE_DB_PASSWORD or service_role!)
SUPABASE_URL = "https://your-project-ref.supabase.co"
SUPABASE_ANON_KEY = "your_supabase_anon_publishable_key"

# Choose "groq" or "gemini" for cloud demo (local runs default to "ollama")
LLM_PROVIDER = "groq"
GROQ_API_KEY = "gsk_your_free_groq_api_key"
GROQ_MODEL = "llama-3.1-8b-instant"

# Or switch to Gemini instead:
# LLM_PROVIDER = "gemini"
# GEMINI_API_KEY = "your_free_gemini_api_key"
# GEMINI_MODEL = "gemini-2.0-flash"

# Optional tuning
RETRIEVAL_TOP_K = "3"
RETRIEVAL_SIMILARITY_THRESHOLD = "0.35"
MAX_UPLOAD_SIZE_MB = "10"
```

5. Click **Deploy!** First startup downloads `all-MiniLM-L6-v2` (~90 MB) once and caches it in memory.

## Step 4: Post-Deploy Portfolio Checklist

1. Open your public `https://<your-app>.streamlit.app` URL.
2. Confirm the sidebar shows your active LLM provider (`Groq` or `Gemini`).
3. Click **Check Full System Health** in the sidebar to verify `embeddings`, `supabase_auth`, and the LLM provider are healthy.
4. Register a test account (or sign in), upload a PDF from `demo/`, and ask a question to confirm grounded citations work end-to-end.
5. Add the live URL to your GitHub repository **About → Website** field and resume/portfolio.

---

## Alternative Free Options (100% Local Ollama)

- **Oracle Cloud Always Free (`VM.Standard.A1.Flex`):** Up to `2 OCPUs / 12 GB RAM / 200 GB storage` — runs Streamlit + `all-MiniLM-L6-v2` + Ollama `qwen2.5:1.5b` 24/7 behind Caddy HTTPS.
- **Temporary Live Interview Link (Cloudflare Tunnel):** Run Streamlit + Ollama locally on your PC, then expose port `8501` via:
  ```powershell
  cloudflared tunnel --url http://localhost:8501
  ```
