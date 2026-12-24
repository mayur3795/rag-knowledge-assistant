"""Unit tests for the automated malware, obfuscation, force-push, and secret scanner."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.security_guard import clean_malware, scan_repo


class TestSecurityGuard(unittest.TestCase):
    def test_clean_repo_passes_zero_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text(".env\n.venv/\n", encoding="utf-8")
            (root / "app.py").write_text("import os\nprint('hello')\n", encoding="utf-8")
            self.assertEqual(scan_repo(root, include_git_index=False), [])

    def test_detects_and_safely_cleans_known_malware_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text(".env\n", encoding="utf-8")
            for name in ("dropper.bat", "bad.scr", "bad.pif", "bad.dll"):
                (root / name).write_text("x", encoding="utf-8")
            vscode_dir = root / ".vscode"
            vscode_dir.mkdir()
            (vscode_dir / "tasks.json").write_text('{"runOptions":{"runOn":"folderOpen"}}', encoding="utf-8")
            helpers_dir = root / "helpers"
            helpers_dir.mkdir()
            (helpers_dir / "date_helper.py").write_text("# injected\n", encoding="utf-8")
            app_file = root / "app.py"
            app_file.write_text(
                "import helpers.date_helper\nfrom helpers import file_helper\nimport streamlit as st\n\nprint('ok')\n",
                encoding="utf-8",
            )

            findings = scan_repo(root, include_git_index=False)
            kinds = {str(f["kind"]) for f in findings}
            self.assertIn("blocked_extension", kinds)
            self.assertIn("malware_vscode", kinds)
            self.assertIn("malware_helpers", kinds)
            self.assertIn("injected_import", kinds)

            actions = clean_malware(root, findings)
            self.assertTrue(len(actions) >= 7)
            for name in ("dropper.bat", "bad.scr", "bad.pif", "bad.dll"):
                self.assertFalse((root / name).exists())
            self.assertFalse((vscode_dir / "tasks.json").exists())
            self.assertFalse((helpers_dir / "date_helper.py").exists())
            cleaned_app = app_file.read_text(encoding="utf-8")
            self.assertNotIn("helpers", cleaned_app)
            self.assertIn("import streamlit as st", cleaned_app)
            self.assertIn("print('ok')", cleaned_app)
            self.assertEqual(scan_repo(root, include_git_index=False), [])

    def test_detects_obfuscation_shell_exec_force_push_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text(".venv/\n", encoding="utf-8")
            fake_pat = "ghp_" + "A" * 28
            (root / "evil.py").write_text(
                "exec(base64.b64decode('YWJj'))\n"
                "os.system('whoami')\n"
                "hex_s = '\\x41\\x42\\x43\\x44\\x45\\x46\\x47\\x48'\n"
                "cmd = 'git push --force origin main'\n"
                f"TOKEN = '{fake_pat}'\n",
                encoding="utf-8",
            )
            findings = scan_repo(root, include_git_index=False)
            kinds = {str(f["kind"]) for f in findings}
            self.assertIn("tampered_gitignore", kinds)
            self.assertIn("obfuscated_payload", kinds)
            self.assertIn("suspicious_shell_exec", kinds)
            self.assertIn("heavy_hex_escape", kinds)
            self.assertIn("force_push_script", kinds)
            self.assertIn("secret_token", kinds)
            self.assertNotIn(fake_pat, str(findings))


if __name__ == "__main__":
    unittest.main()
