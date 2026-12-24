"""Local pre-push security guard for Mini Knowledge AI (pure stdlib, zero dependencies).

Checks tracked files, staged files, and outgoing commits for:
- Dropper/script extensions (.bat, .cmd, .ps1, .vbs, .sh, .exe, .dll, etc.)
- Malicious VS Code auto-run configs (.vscode/tasks.json with `folderOpen`)
- Known injected `helpers/` loader modules and `import helpers.*` statements
- Tracked secret files (.env, secrets.toml, *.pem, *.key)
- Tampered .gitignore missing the `.env` protection rule
- High-confidence leaked credentials (GitHub PAT, Groq, Gemini, OpenAI, JWT)

Usage:
  python scripts/security_guard.py --check
  python scripts/security_guard.py --clean
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BLOCKED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".bat",
        ".cmd",
        ".ps1",
        ".psm1",
        ".vbs",
        ".vbe",
        ".wsf",
        ".hta",
        ".jse",
        ".sh",
        ".bash",
        ".zsh",
        ".exe",
        ".dll",
        ".scr",
        ".com",
        ".msi",
        ".sys",
    }
)

BLOCKED_SECRET_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".env.local",
        ".streamlit/secrets.toml",
    }
)

SUSPICIOUS_VSCODE_FILES: frozenset[str] = frozenset(
    {
        ".vscode/tasks.json",
        ".vscode/eslint",
        ".vscode/eslint-check.sh",
        ".vscode/eslint-check.cmd",
        ".vscode/spellright.dict",
    }
)

INJECTED_IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+helpers(?:\.[A-Za-z0-9_]+)?\b.*$", re.MULTILINE)
SECRET_TOKEN_RE = re.compile(
    r"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gsk_[A-Za-z0-9]{20,}|"
    r"AIza[A-Za-z0-9_-]{30,}|sk-[A-Za-z0-9]{32,}|"
    r"service_role[\"']?\s*[:=]\s*[\"']?eyJ[A-Za-z0-9_-]{15,})"
)

SCAN_TEXT_SUFFIXES: frozenset[str] = frozenset(
    {".py", ".md", ".yml", ".yaml", ".toml", ".txt", ".json", ".example"}
)


def _git(repo_root: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    return res.stdout if res.returncode == 0 else ""


def _is_malicious_tasks_json(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
        return "folderopen" in text.lower() or "eslint-check" in text.lower()
    except OSError:
        return False


def scan_repo(repo_root: Path = ROOT, *, include_git_index: bool = True) -> list[dict[str, str]]:
    """Return structured security findings without ever printing secret token values."""
    findings: list[dict[str, str]] = []

    rel_paths: set[str] = set()
    if include_git_index:
        for line in _git(repo_root, "ls-files").splitlines():
            clean = line.strip().replace("\\", "/")
            if clean:
                rel_paths.add(clean)
        for line in _git(repo_root, "diff", "--cached", "--name-only").splitlines():
            clean = line.strip().replace("\\", "/")
            if clean:
                rel_paths.add(clean)
    else:
        for p in repo_root.rglob("*"):
            if p.is_file() and ".git" not in p.parts and ".venv" not in p.parts:
                rel_paths.add(p.relative_to(repo_root).as_posix())

    # 1. Check .gitignore still protects .env
    gi = repo_root / ".gitignore"
    if gi.is_file():
        gi_lines = {line.strip() for line in gi.read_text(encoding="utf-8", errors="ignore").splitlines()}
        if ".env" not in gi_lines:
            findings.append(
                {"severity": "CRITICAL", "kind": "tampered_gitignore", "path": ".gitignore", "detail": "Missing `.env` ignore rule."}
            )

    # 2. Inspect every tracked/staged file
    for rel in sorted(rel_paths):
        full = repo_root / rel
        low = rel.lower()
        ext = Path(rel).suffix.lower()

        if rel == "scripts/security_guard.py" or rel == "tests/test_security_guard.py":
            continue

        if low in BLOCKED_SECRET_FILENAMES or ext in {".pem", ".key", ".p12", ".pfx"}:
            findings.append(
                {"severity": "CRITICAL", "kind": "tracked_secret_file", "path": rel, "detail": "Secret file must never be committed."}
            )
            continue

        if ext in BLOCKED_EXTENSIONS:
            findings.append(
                {"severity": "CRITICAL", "kind": "blocked_extension", "path": rel, "detail": f"Blocked script/binary extension `{ext}`."}
            )

        if low in SUSPICIOUS_VSCODE_FILES:
            if low.endswith("tasks.json") and not _is_malicious_tasks_json(full):
                pass
            else:
                findings.append(
                    {"severity": "CRITICAL", "kind": "malware_vscode", "path": rel, "detail": "Suspicious VS Code auto-run artifact."}
                )

        if low.startswith("helpers/"):
            findings.append(
                {"severity": "CRITICAL", "kind": "malware_helpers", "path": rel, "detail": "Known injected `helpers/` payload path."}
            )

        if not full.is_file():
            continue

        if ext == ".py":
            text = full.read_text(encoding="utf-8", errors="ignore")
            if INJECTED_IMPORT_RE.search(text):
                findings.append(
                    {"severity": "CRITICAL", "kind": "injected_import", "path": rel, "detail": "Contains injected `helpers.*` import."}
                )

        if ext in SCAN_TEXT_SUFFIXES:
            text = full.read_text(encoding="utf-8", errors="ignore")
            match = SECRET_TOKEN_RE.search(text)
            if match:
                prefix = match.group(0)[:6]
                findings.append(
                    {"severity": "CRITICAL", "kind": "secret_token", "path": rel, "detail": f"Detected credential pattern starting with `{prefix}...` (redacted)."}
                )

    return findings


def clean_malware(repo_root: Path = ROOT, findings: list[dict[str, str]] | None = None) -> list[str]:
    """Safely remove ONLY high-confidence malware artifacts and injected `helpers.*` imports.

    Never deletes `.env` from disk, never alters normal application logic, and never
    rewrites secret tokens automatically.
    """
    active = findings if findings is not None else scan_repo(repo_root)
    actions: list[str] = []

    for item in active:
        kind = item["kind"]
        rel = item["path"]
        target = repo_root / rel

        if kind in {"blocked_extension", "malware_vscode", "malware_helpers"}:
            if target.is_file():
                target.unlink()
                actions.append(f"Removed file: {rel}")
            _git(repo_root, "rm", "--cached", "--ignore-unmatch", "-f", "--", rel)
        elif kind == "injected_import" and target.is_file():
            original = target.read_text(encoding="utf-8", errors="ignore")
            cleaned = INJECTED_IMPORT_RE.sub("", original)
            cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
            if cleaned != original:
                target.write_text(cleaned, encoding="utf-8")
                actions.append(f"Stripped injected helpers import: {rel}")
        elif kind == "tracked_secret_file":
            _git(repo_root, "rm", "--cached", "--ignore-unmatch", "--", rel)
            actions.append(f"Untracked secret file (kept locally on disk): {rel}")

    # Clean empty helpers/ directory if present
    helpers_dir = repo_root / "helpers"
    if helpers_dir.is_dir() and not any(helpers_dir.iterdir()):
        helpers_dir.rmdir()
        actions.append("Removed empty directory: helpers/")

    return actions


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-push malware & secret guard.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Scan and exit non-zero on findings (default).")
    group.add_argument("--clean", action="store_true", help="Safely remove known malware artifacts and re-check.")
    parser.add_argument("--json", action="store_true", help="Output JSON report.")
    args = parser.parse_args()

    findings = scan_repo(ROOT)
    actions: list[str] = []
    if args.clean and findings:
        actions = clean_malware(ROOT, findings)
        findings = scan_repo(ROOT)

    if args.json:
        print(json.dumps({"ok": len(findings) == 0, "actions": actions, "findings": findings}, indent=2))
    else:
        for act in actions:
            print(f"[CLEANED] {act}")
        if findings:
            print(f"[SECURITY GUARD BLOCKED] Found {len(findings)} suspicious item(s):")
            for item in findings:
                print(f"  - [{item['severity']}] {item['kind']}: {item['path']} — {item['detail']}")
            print("Run `python scripts/security_guard.py --clean` to remove known malware artifacts safely.")
        else:
            print("[SECURITY GUARD OK] 0 malware, dropper, or secret issues found.")

    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
