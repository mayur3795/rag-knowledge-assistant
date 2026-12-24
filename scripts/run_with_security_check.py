"""Pre-build / pre-run security gate for Mini Knowledge AI (Python equivalent of `prebuild`).

Aborts immediately if `scripts/security_guard.py --check` finds any malware, dropper,
obfuscation, force-push script, or hardcoded secret.

Usage:
  .venv\\Scripts\\python.exe scripts/run_with_security_check.py --build
  .venv\\Scripts\\python.exe scripts/run_with_security_check.py --test
  .venv\\Scripts\\python.exe scripts/run_with_security_check.py --app
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="Security-gated build/test/app runner.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build", action="store_true", help="Compile-check all Python files.")
    group.add_argument("--test", action="store_true", help="Run full unittest suite.")
    group.add_argument("--app", action="store_true", help="Launch Streamlit app.")
    args = parser.parse_args()

    guard = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "security_guard.py"), "--check"],
        cwd=ROOT,
        check=False,
    )
    if guard.returncode != 0:
        print("[SECURITY GATE] Aborted: resolve security findings before continuing.", file=sys.stderr)
        return guard.returncode

    if args.build:
        cmd = [sys.executable, "-m", "compileall", "-q", "app.py", "src", "scripts", "tests"]
    elif args.test:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"]
    else:
        cmd = [sys.executable, "-m", "streamlit", "run", "app.py", "--server.port", "8501", "--server.headless", "true"]

    return subprocess.run(cmd, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
