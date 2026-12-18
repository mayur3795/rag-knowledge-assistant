# Complete Project Security Audit, Malicious Code Cleanup & Git Protection Report

**Project:** Mini Knowledge AI – RAG Assistant  
**Workspace:** `D:\Mayur Bhagat\workspace\llm\Minimal-Rag-system`  
**Audit Date:** 2026-12-18  
**Overall Classification:** **CLEAN WITH WARNINGS** *(No malicious code, no exposed credentials, all Phase 1–9 tests and live E2E checks pass; `.venv/` and `.cache/` contain normal third-party runtime assets excluded via `.gitignore`, `pip-audit` is not installed in `.venv`, and OS-level `Get-ScheduledTask` / `%APPDATA%\Code\User\settings.json` were inaccessible inside the sandbox, while `.vscode/` does not exist in the workspace and Git has no `core.hooksPath`, `push.autoSetupRemote`, or `remote.*` configured.)*

---

## 1. Complete Workspace File & Folder Inventory

### Summary Counts (Post-Cleanup Final State)
- **Project Files Outside `.venv/`, `.cache/`, `.git/`, and `__pycache__/`:** `85` files total (`84` pre-existing project files + `docs/security-cleanup-audit-report.md`).
- **Hidden Entries at Project Root:** `.cache`, `.env`, `.env.example`, `.git` *(created externally at `14:50:38` with `.git/gk`, `0` commits, `0` remotes)*, `.gitignore`, `.venv`.
- **`.git` Directory Present:** `True` *(externally created at `14:50:38`; zero commits, zero staged files, zero remotes; agent ran zero write Git commands)*.
- **Restricted Scripts / Executables / Archives Outside `.venv/` & `.cache/`:** `0` (`[]`).
- **Double-Extension Files (e.g., `*.pdf.exe`):** `0` (`[]`).
- **Restricted Extensions Inside `.venv/` & `.cache/` (Third-Party Package Assets Only — Baseline Scan):**
  - `.js`: `325` (Streamlit frontend bundle & altair/pydeck static assets inside `.venv/`)
  - `.gz`: `104` (matplotlib/pyarrow/package compressed data inside `.venv/` and `.cache/`)
  - `.exe`: `46` (Python, pip, PyTorch, uvicorn, click/setuptools Windows stubs inside `.venv/`)
  - `.dll`: `34` (PyTorch, PyMuPDF, ONNX Runtime, OpenSSL/libffi native libraries inside `.venv/`)
  - `.bat`: `2` (`.venv\Scripts\activate.bat`, `deactivate.bat`)
  - `.pem`: `2` (`certifi` / `urllib3` CA bundles inside `.venv/`)
  - `.sh`: `1` (`.venv\Scripts\activate` / POSIX shell helper)
  - `.ps1`: `1` (`.venv\Scripts\Activate.ps1`)
  - All of `.venv/` and `.cache/` are excluded by `.gitignore`.

### Active Project Structure Audited (Outside `.venv/`, `.cache/`, `.git/`, `__pycache__/`)
- **Root (`6` files):** `.env`, `.env.example`, `.gitignore`, `README.md`, `app.py`, `requirements.txt`.
- **Application Core (`src/`, `24` files):** `src/__init__.py`, `src/config.py`, `src/database.py`, `src/exceptions.py`, `src/observability.py`, `src/models/*` (`5` files), `src/repositories/*` (`4` files), `src/services/*` (`10` files).
- **Database Migrations (`migrations/`, `8` files):** `001`–`004` forward & rollback SQL migrations.
- **Operational & Verification Scripts (`scripts/`, `9` files):** `__init__.py`, `benchmark_rag.py`, `promote_admin.py`, `test_supabase_connection.py`, `verify_e2e_ingestion.py`, `verify_e2e_phase8_auth.py`, `verify_e2e_rag.py`, `verify_e2e_retrieval.py`, `verify_rls_db.py`.
- **Automated Test Suite (`tests/`, `22` files):** `__init__.py` + `21` unit/integration/security/UI test modules (`126` test cases).
- **Documentation (`docs/`, `16` files including this report):** architecture, configuration/secrets, database reliability, dependency audit, deployment readiness, error handling, final acceptance, observability, performance benchmark (Stage 9.8), performance optimization (Phase 7), Phase 7/8/9 reports, security audit, and this report.

---

## 2. Malicious Code & Behavior Static Audit

Static Python AST parsing and regex pattern scanning across all project source, script, migration, test, and configuration files (excluding `.env` secret values) found:

- **Dangerous Execution Calls (`eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `os.spawn*`, `subprocess.*`, `base64.b64decode`, `zlib.decompress`, `marshal.loads`, `pickle.loads`, `ctypes.*`, `webbrowser.open`):** **0 matches** across all Python files.
- **Suspicious Modules (`subprocess`, `ctypes`, `winreg`, `pickle`, `marshal`, `pty`, `telnetlib`, `ftplib`, `socket`):** **0 imports** across all Python files.
- **External Network Destinations in Code/Tests:** Limited strictly to:
  - Configured Supabase HTTPS endpoints (`*.supabase.co` in `src/config.py` and synthetic mocks in `tests/`).
  - Configured local Ollama endpoint (`http://localhost:11434` in `src/config.py`, `src/services/llm_service.py`, `.env.example`, and `tests/`).
  - Synthetic non-routable test strings (`https://example.com/...`, `https://internal.local` in `tests/`).
- **Hardcoded Credentials / JWT / Private Key Patterns Outside `.env`:**
  - `0` real JWT tokens (`eyJ...`), `0` private key PEM headers, `0` PostgreSQL connection URIs, `0` production secrets.
  - Only synthetic unit-test fixtures (`password="super-secret-password"` in `tests/test_database.py`, `password="user123"` in `tests/test_document_extractor.py`).
- **`service_role` Usage Audit:**
  - `.env` holds `SUPABASE_SERVICE_ROLE` strictly for administrative/verification scripts (`scripts/promote_admin.py` / test helpers), while `src/config.py` explicitly rejects `service_role` JWTs if supplied as `SUPABASE_ANON_KEY`, and user-facing operations use authenticated user JWTs via `SupabaseRestClient` + PostgreSQL RLS.
- **Environment Variable Presence Check (Keys Only; Values Never Printed):**
  - Verified all `28` expected keys in `.env` are present and non-empty (`APP_ENV`, `LOG_LEVEL`, `SUPABASE_DB_*`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE`, `EMBEDDING_MODEL_NAME`, `MODEL_CACHE_DIR`, `MAX_UPLOAD_SIZE_MB`, `RETRIEVAL_*`, `TEST_USER_*`, `OLLAMA_*`, `RAG_*`).

---

## 3. Dependency & Supply-Chain Audit

- **`pip check`:** `No broken requirements found.`
- **`pip list -v`:** Every installed package resolves inside `.venv\Lib\site-packages` with installer `pip` (`0` editable/VCS/unexpected external package installs).
- **`requirements.txt`:** Contains only the `8` core runtime dependencies (`streamlit`, `python-dotenv`, `requests`, `psycopg[binary]`, `pgvector`, `PyMuPDF`, `sentence-transformers`, `numpy`), all actively used by the application.
- **`pip-audit`:** Not installed in `.venv` (`WARNING: Package(s) not found: pip-audit`), so no automated CVE database scan was executed offline; dependency installation was intentionally withheld to preserve the minimal locked environment.

---

## 4. Safe Cleanup & Code Hygiene Actions

### Items Removed (Unused Imports Only)
1. [document_extractor.py](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/src/services/document_extractor.py): Removed unused imported constants `DEFAULT_MAX_EXTRACTED_TEXT_CHARS` and `DEFAULT_MAX_PDF_PAGES` (lines 11–12; `ResourceLimitsConfig` values are loaded via `load_resource_limits_config()`).
2. [test_error_handling.py](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/tests/test_error_handling.py): Removed unused imports `RetrievalResponse` and `RetrievedChunk` (line 39).
3. [test_security_isolation.py](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/tests/test_security_isolation.py): Removed unused import `DocumentChunk` (line 12).

### Items Evaluated & Deliberately Preserved
- **`src/models/__init__.py`:** Imports are public package re-exports exposed via `__all__` — preserved.
- **`scripts/verify_e2e_ingestion.py`, `scripts/verify_e2e_retrieval.py`, `scripts/verify_e2e_rag.py`:** Documented in [README.md](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/README.md) (and Phase 7 docs) as standalone pipeline verification scripts — preserved.
- **`docs/performance-optimization.md` vs `docs/performance-benchmark.md`:** Distinct Phase 7 optimization report vs Stage 9.8 full benchmark report, both referenced across README/docs — preserved.
- **`.venv/` and `.cache/`:** Required local runtime environment and cached HuggingFace `all-MiniLM-L6-v2` weights (`local_files_only=True`) — preserved and excluded from Git.

---

## 5. Git Configuration & Repository Protection Audit

### Current Git & IDE State
- **Git Version:** `git version 2.54.0.windows.1`
- **Local `.git` Repository:** Initially `False` at the start of the audit; at `18-12-2026 14:50:38`, an external/IDE process (evidenced by `.git/gk`, GitKraken metadata) initialized `.git` on branch `main`.
  - `git status`: `On branch main`, `No commits yet`, nothing staged; untracked list contains only `.env.example`, `.gitignore`, `README.md`, `app.py`, `docs/`, `migrations/`, `requirements.txt`, `scripts/`, `src/`, `tests/`.
  - `.env`, `.venv/`, `.cache/`, and `__pycache__/` are confirmed excluded by `.gitignore`.
  - `.git/config`: No `remote.*` configured.
  - `.git/hooks/`: Contains only Git default `.sample` files (no active hooks).
  - The agent executed **zero** Git initialization, staging, commit, remote, or push commands.
- **Workspace `.vscode` Folder:** **Absent** (`Test-Path .vscode` -> `False`).
- **Global/System Git Config Checks:**
  - `core.hooksPath`: Not set.
  - `push.autoSetupRemote`: Not set.
  - `remote.*`: No remotes configured.
  - Remaining system/user settings (`diff.astextplain`, `filter.lfs`, `http.sslbackend=schannel`, `credential.helper=manager`, `user.email`) contain no auto-commit or auto-push triggers.
- **Unverified Host Paths (Sandbox Boundary):**
  - Windows Task Scheduler CIM query (`Get-ScheduledTask`) and `%APPDATA%\Code\User\settings.json` were blocked by sandbox access permissions (`Access to a CIM resource was not available to the client` / `Access is denied`).

### Hardened `.gitignore` Policy
Updated [.gitignore](file:///d:/Mayur%20Bhagat/workspace/llm/Minimal-Rag-system/.gitignore) to explicitly exclude:
- **Environments & caches:** `.venv/`, `venv/`, `env/`, `.cache/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `build/`, `dist/`, `*.egg-info/`.
- **Secrets & environment files:** `.env`, `.env.local`, `.env.*` (with `!.env.example` exception), `*.env`, `.streamlit/secrets.toml`, `*credentials*`, `*secret*`.
- **Restricted script extensions:** `*.bat`, `*.cmd`, `*.ps1`, `*.psm1`, `*.vbs`, `*.vbe`, `*.wsf`, `*.hta`, `*.js`, `*.jse`, `*.sh`, `*.bash`, `*.zsh`.
- **Restricted executables & binaries:** `*.exe`, `*.dll`, `*.scr`, `*.com`, `*.msi`, `*.sys`, `*.bin`.
- **Restricted archives:** `*.zip`, `*.rar`, `*.7z`, `*.tar`, `*.gz`, `*.tgz`.
- **Keys, certificates, dumps, logs & temporary leftovers:** `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.keystore`, `*.crt`, `*.cer`, `*.sql.dump`, `*.dump`, `*.sqlite`, `*.db`, `*.log`, `*.tmp`, `*.bak`, `*.swp`, `.vscode/`, `.idea/`, `.DS_Store`, `Thumbs.db`.

---

## 6. Future Git Hook Protection Plan (Manual Opt-In Only)

> **Important:** No active `.git/hooks/` scripts were created or enabled without explicit approval (`.git/hooks/` contains only default `.sample` files). When you explicitly approve configuring Git hooks, install these two hooks inside `.git/hooks/` (`#!/usr/bin/env python3`).

### Planned `pre-commit` Hook (`.git/hooks/pre-commit`)
Blocks committing any staged file if:
1. Filename matches `.env`, `.env.local`, `.streamlit/secrets.toml`, or any restricted extension (`.bat`, `.cmd`, `.ps1`, `.psm1`, `.vbs`, `.vbe`, `.wsf`, `.hta`, `.js`, `.jse`, `.sh`, `.bash`, `.zsh`, `.exe`, `.dll`, `.scr`, `.com`, `.msi`, `.sys`, `.bin`, `.zip`, `.rar`, `.7z`, `.tar`, `.gz`, `.tgz`, `.pem`, `.key`, `.p12`, `.pfx`, `.keystore`, `.crt`, `.cer`, `.dump`, `.sqlite`, `.db`, `.log`, `.tmp`, `.bak`).
2. Filename has a suspicious double extension (e.g., `*.pdf.exe`, `*.txt.ps1`).
3. Staged diff/blob matches high-confidence secret signatures (`eyJ...` JWT outside unit tests, private-key PEM headers, PostgreSQL URIs with embedded credentials, non-placeholder `SUPABASE_SERVICE_ROLE` / `SUPABASE_DB_PASSWORD` / `SUPABASE_ANON_KEY`).
4. Staged file size exceeds `2 MB` (prevents accidental binary/model commits).

### Planned `pre-push` Hook (`.git/hooks/pre-push`)
Prevents accidental or automated pushes until explicitly approved:
1. Checks an explicit manual confirmation environment variable (`ALLOW_GIT_PUSH=1`) and aborts automated background pushes cleanly with exit code `1`.
2. Re-runs the restricted-extension and secret scanner across commits being pushed (`git diff --name-only <remote_sha>..HEAD`).

---

## 7. Post-Cleanup Verification Results

All checks below were executed **after** the cleanup and `.gitignore` updates:

| Check | Command | Observed Result | Status |
| --- | --- | --- | --- |
| Bytecode compilation | `.\.venv\Scripts\python.exe -m compileall -q app.py src scripts tests` | Exit code `0` | **PASS** |
| Dependency integrity | `.\.venv\Scripts\python.exe -m pip check` | `No broken requirements found.` | **PASS** |
| Full automated test suite | `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` | `Ran 126 tests in 58.979s` — `OK` (`0` failures, `0` errors) | **PASS** |
| Streamlit health endpoint | Headless startup on port `8599` + `/_stcore/health` | `STREAMLIT_HEALTH: 200 ok` | **PASS** |
| Supabase DB & pgvector | `.\.venv\Scripts\python.exe scripts/test_supabase_connection.py` | Connected (`postgres`), `pgvector 0.8.2`, `vector(384)` | **PASS** |
| Live PostgreSQL RLS | `.\.venv\Scripts\python.exe scripts/verify_rls_db.py` | `9/9` checks passed (`0` rows persisted) | **PASS** |
| Live 2-user Auth, PostgREST & RAG E2E | `.\.venv\Scripts\python.exe scripts/verify_e2e_phase8_auth.py` | All checks passed (median retrieval `858.7ms`, User A/B RAG + isolation + prompt guard + disabled-user rejection + cleanup) | **PASS** |
| Ollama health & model | `OllamaService().check_health()` | `available=True`, `model_installed=True`, `configured_model='qwen2.5:1.5b'` | **PASS** |
| Final Supabase DB counts | SQL query on `documents`, `document_chunks`, `user_profiles`, `auth.users` | `(0, 0, 2, 2)` — zero synthetic documents/chunks remaining | **PASS** |
| Git write-protection guarantee | `git status` & `.git/config` | `0` commits, `0` staged files, `0` remotes, `.env`/`.venv`/`.cache` ignored; note `.git` (`14:50:38`, `.git/gk`) created externally | **PASS (WITH NOTE)** |
