"""Unit tests for the local pre-push security guard (malware & secret blocker)."""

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
            findings = scan_repo(root, include_git_index=False)
            self.assertEqual(findings, [])

    def test_detects_and_safely_cleans_known_malware_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text(".env\n", encoding="utf-8")
            (root / "dropper.bat").write_text("@echo off\necho bad\n", encoding="utf-8")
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
            kinds = {f["kind"] for f in findings}
            self.assertIn("blocked_extension", kinds)
            self.assertIn("malware_vscode", kinds)
            self.assertIn("malware_helpers", kinds)
            self.assertIn("injected_import", kinds)

            actions = clean_malware(root, findings)
            self.assertTrue(len(actions) >= 4)
            self.assertFalse((root / "dropper.bat").exists())
            self.assertFalse((vscode_dir / "tasks.json").exists())
            self.assertFalse((helpers_dir / "date_helper.py").exists())
            cleaned_app = app_file.read_text(encoding="utf-8")
            self.assertNotIn("helpers", cleaned_app)
            self.assertIn("import streamlit as st", cleaned_app)
            self.assertIn("print('ok')", cleaned_app)
            self.assertEqual(scan_repo(root, include_git_index=False), [])

    def test_detects_tampered_gitignore_and_redacts_secret_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text(".venv/\n", encoding="utf-8")
            fake_pat = "ghp_" + "A" * 28
            (root / "config.py").write_text(f"TOKEN = '{fake_pat}'\n", encoding="utf-8")
            findings = scan_repo(root, include_git_index=False)
            kinds = {f["kind"] for f in findings}
            self.assertIn("tampered_gitignore", kinds)
            self.assertIn("secret_token", kinds)
            rendered = str(findings)
            self.assertNotIn(fake_pat, rendered)


if __name__ == "__main__":
    unittest.main()
