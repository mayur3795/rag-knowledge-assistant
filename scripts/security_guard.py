"""Automated malware, dropper, obfuscation, force-push, and secret scanner (pure stdlib).

Modes:
  python scripts/security_guard.py --audit-all       # Full recursive repo audit (Phase 1 style)
  python scripts/security_guard.py --check           # Strict check on tracked/staged files (CI & pre-push)
  python scripts/security_guard.py --check --staged  # Strict check on staged files (pre-commit)
  python scripts/security_guard.py --clean           # Safely remove dangerous/malware artifacts
  python scripts/security_guard.py --clean-staged    # Pre-commit auto-remove dangerous staged files & check
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS: frozenset[str] = frozenset(
    {".venv", "venv", ".cache", "__pycache__", "node_modules", "vendor", "build", "dist"}
)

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
        ".exe",
        ".dll",
        ".scr",
        ".pif",
        ".com",
        ".msi",
        ".sys",
        ".sh",
        ".bash",
        ".zsh",
    }
)

BLOCKED_SECRET_FILENAMES: frozenset[str] = frozenset(
    {".env", ".env.local", ".streamlit/secrets.toml"}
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

INJECTED_IMPORT_RE = re.compile(
    r"^\s*(?:import|from)\s+helpers(?:\.[A-Za-z0-9_]+)?\b.*$",
    re.MULTILINE,
)

LINE_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "obfuscated_payload",
        re.compile(
            r"(eval\s*\(\s*atob\s*\(|new\s+Function\s*\(|"
            r"(?:exec|eval)\s*\([^)]*(?:base64\.b64decode|codecs\.decode|zlib\.decompress)|"
            r"Buffer\.from\s*\([^)]*base64)"
        ),
        "Obfuscated or dynamically executed encoded payload.",
    ),
    (
        "heavy_hex_escape",
        re.compile(r"(?:\\x[0-9a-fA-F]{2}){8,}"),
        "Long hex-escaped string sequence.",
    ),
    (
        "suspicious_shell_exec",
        re.compile(
            r"(\bos\.system\s*\(|curl\s+[^|\n]*\|\s*(?:sh|bash)|"
            r"powershell(?:\.exe)?\s+-(?:enc|encodedcommand|nop|w\s+hidden)|"
            r"reverse.?shell|\bxmrig\b|stratum\+tcp)"
        ),
        "Unauthorized shell/downloader/miner execution pattern.",
    ),
    (
        "injected_import",
        re.compile(r"^\s*(?:import|from)\s+helpers(?:\.[A-Za-z0-9_]+)?\b"),
        "Known injected `helpers.*` malware loader import.",
    ),
    (
        "force_push_script",
        re.compile(r"git\s+push\s+(?:--force(?!-with-lease)|-f\b)"),
        "Destructive `git push --force` / `-f` command.",
    ),
    (
        "secret_token",
        re.compile(
            r"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gsk_[A-Za-z0-9]{20,}|"
            r"AIza[A-Za-z0-9_-]{30,}|sk-[A-Za-z0-9]{32,}|"
            r"service_role[\"']?\s*[:=]\s*[\"']?eyJ[A-Za-z0-9_-]{15,})"
        ),
        "Hardcoded credential / API token pattern (redacted).",
    ),
)

SCAN_TEXT_SUFFIXES: frozenset[str] = frozenset(
    {".py", ".js", ".ts", ".tsx", ".md", ".yml", ".yaml", ".toml", ".txt", ".json", ".example"}
)

EXEMPT_SELF_PATHS: frozenset[str] = frozenset(
    {"scripts/security_guard.py", "tests/test_security_guard.py"}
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
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        return "folderopen" in text or "eslint-check" in text
    except OSError:
        return False


def _collect_paths(repo_root: Path, *, mode: str) -> list[str]:
    paths: set[str] = set()
    if mode == "audit_all":
        for p in repo_root.rglob("*"):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(repo_root).parts
            if any(part in SKIP_DIRS for part in rel_parts):
                continue
            if rel_parts and rel_parts[0] == ".git":
                continue
            paths.add(p.relative_to(repo_root).as_posix())
    elif mode == "staged":
        for line in _git(repo_root, "diff", "--cached", "--name-only", "--diff-filter=ACMR").splitlines():
            clean = line.strip().replace("\\", "/")
            if clean:
                paths.add(clean)
    else:  # tracked + staged
        for line in _git(repo_root, "ls-files").splitlines():
            clean = line.strip().replace("\\", "/")
            if clean:
                paths.add(clean)
        for line in _git(repo_root, "diff", "--cached", "--name-only", "--diff-filter=ACMR").splitlines():
            clean = line.strip().replace("\\", "/")
            if clean:
                paths.add(clean)
    return sorted(paths)


def scan_repo(
    repo_root: Path = ROOT,
    *,
    include_git_index: bool = True,
    mode: str | None = None,
) -> list[dict[str, object]]:
    """Return structured findings with exact path, line number, type, and redacted match."""
    resolved_mode = mode if mode is not None else ("tracked" if include_git_index else "audit_all")
    findings: list[dict[str, object]] = []

    # Check custom non-sample hooks inside .git/hooks during full audit
    if resolved_mode == "audit_all":
        hooks_dir = repo_root / ".git" / "hooks"
        if hooks_dir.is_dir():
            for hp in sorted(hooks_dir.iterdir()):
                if hp.is_file() and not hp.name.endswith(".sample"):
                    findings.append(
                        {
                            "severity": "WARNING",
                            "kind": "custom_git_hook",
                            "path": hp.relative_to(repo_root).as_posix(),
                            "line": 0,
                            "match": hp.name,
                            "detail": "Custom non-sample hook inside .git/hooks/.",
                        }
                    )

    # Check .gitignore protects .env
    gi = repo_root / ".gitignore"
    if resolved_mode != "staged" and gi.is_file():
        gi_lines = {line.strip() for line in gi.read_text(encoding="utf-8", errors="ignore").splitlines()}
        if ".env" not in gi_lines:
            findings.append(
                {
                    "severity": "CRITICAL",
                    "kind": "tampered_gitignore",
                    "path": ".gitignore",
                    "line": 0,
                    "match": "<missing .env>",
                    "detail": "Missing `.env` ignore rule.",
                }
            )

    # Check suspicious Python lifecycle hooks (setup.py)
    setup_py = repo_root / "setup.py"
    if setup_py.is_file():
        stxt = setup_py.read_text(encoding="utf-8", errors="ignore")
        if "cmdclass" in stxt and ("os.system" in stxt or "subprocess" in stxt):
            findings.append(
                {
                    "severity": "CRITICAL",
                    "kind": "suspicious_lifecycle",
                    "path": "setup.py",
                    "line": 1,
                    "match": "cmdclass + shell exec",
                    "detail": "Suspicious install lifecycle hook.",
                }
            )

    for rel in _collect_paths(repo_root, mode=resolved_mode):
        if rel in EXEMPT_SELF_PATHS:
            continue
        # Never read or expose local .env contents in audit_all; only flag if tracked/staged!
        if rel == ".env" and resolved_mode == "audit_all":
            continue

        full = repo_root / rel
        low = rel.lower()
        ext = Path(rel).suffix.lower()

        if low in BLOCKED_SECRET_FILENAMES or ext in {".pem", ".key", ".p12", ".pfx"}:
            findings.append(
                {
                    "severity": "CRITICAL",
                    "kind": "tracked_secret_file",
                    "path": rel,
                    "line": 0,
                    "match": rel,
                    "detail": "Secret file must never be committed.",
                }
            )
            continue

        if ext in BLOCKED_EXTENSIONS:
            findings.append(
                {
                    "severity": "CRITICAL",
                    "kind": "blocked_extension",
                    "path": rel,
                    "line": 0,
                    "match": ext,
                    "detail": f"Blocked script/executable extension `{ext}`.",
                }
            )

        if low in SUSPICIOUS_VSCODE_FILES:
            if not (low.endswith("tasks.json") and not _is_malicious_tasks_json(full)):
                findings.append(
                    {
                        "severity": "CRITICAL",
                        "kind": "malware_vscode",
                        "path": rel,
                        "line": 0,
                        "match": rel,
                        "detail": "Suspicious VS Code auto-run artifact.",
                    }
                )

        if low.startswith("helpers/"):
            findings.append(
                {
                    "severity": "CRITICAL",
                    "kind": "malware_helpers",
                    "path": rel,
                    "line": 0,
                    "match": rel,
                    "detail": "Known injected `helpers/` payload path.",
                }
            )

        if not full.is_file():
            continue

        # Scan source/config/workflow files line-by-line (skip prose docs for force-push warnings)
        is_doc = ext == ".md"
        if ext in SCAN_TEXT_SUFFIXES or full.name in {"pre-push", "pre-commit"}:
            try:
                lines = full.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for line_no, line in enumerate(lines, start=1):
                for kind, pattern, detail in LINE_PATTERNS:
                    if kind in {"force_push_script", "suspicious_shell_exec"} and is_doc:
                        continue
                    match = pattern.search(line)
                    if match:
                        snippet = match.group(0)[:80]
                        if kind == "secret_token":
                            snippet = snippet[:6] + "...[REDACTED]"
                        findings.append(
                            {
                                "severity": "CRITICAL",
                                "kind": kind,
                                "path": rel,
                                "line": line_no,
                                "match": snippet,
                                "detail": detail,
                            }
                        )

    return findings


def clean_malware(repo_root: Path = ROOT, findings: list[dict[str, object]] | None = None) -> list[str]:
    """Safely remove dangerous extensions, malware artifacts, and injected `helpers.*` imports.

    Never deletes `.env` from disk and never alters legitimate application logic.
    """
    active = findings if findings is not None else scan_repo(repo_root)
    actions: list[str] = []

    for item in active:
        kind = str(item["kind"])
        rel = str(item["path"])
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
                _git(repo_root, "add", "--", rel)
        elif kind == "tracked_secret_file":
            _git(repo_root, "rm", "--cached", "--ignore-unmatch", "--", rel)
            actions.append(f"Untracked secret file (kept on disk): {rel}")

    helpers_dir = repo_root / "helpers"
    if helpers_dir.is_dir() and not any(helpers_dir.iterdir()):
        helpers_dir.rmdir()
        actions.append("Removed empty directory: helpers/")

    return actions


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated malware, dropper & secret scanner.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--audit-all", action="store_true", help="Full recursive repo audit.")
    group.add_argument("--check", action="store_true", help="Strict check on tracked/staged files.")
    group.add_argument("--clean", action="store_true", help="Clean malware artifacts & re-check.")
    group.add_argument("--clean-staged", action="store_true", help="Pre-commit cleanup & strict staged scan.")
    parser.add_argument("--staged", action="store_true", help="Limit --check to staged files.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args()

    if args.audit_all:
        mode = "audit_all"
    elif args.clean_staged or args.staged:
        mode = "staged"
    else:
        mode = "tracked"

    findings = scan_repo(ROOT, mode=mode)
    actions: list[str] = []
    if (args.clean or args.clean_staged) and findings:
        actions = clean_malware(ROOT, findings)
        findings = scan_repo(ROOT, mode=mode)

    if args.json:
        print(json.dumps({"ok": len(findings) == 0, "mode": mode, "actions": actions, "findings": findings}, indent=2))
    else:
        for act in actions:
            print(f"[CLEANED] {act}")
        if findings:
            print(f"[SECURITY GUARD BLOCKED] Found {len(findings)} item(s) ({mode}):")
            for item in findings:
                loc = f"{item['path']}:{item['line']}" if int(item["line"]) > 0 else str(item["path"])
                print(f"  - [{item['severity']}] {item['kind']} | {loc} | {item['match']} — {item['detail']}")
        else:
            print(f"[SECURITY GUARD OK] 0 malware, dropper, or secret issues found ({mode}).")

    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
