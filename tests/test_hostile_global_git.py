"""Regression test: test_check.py and test_suggest.py stay green under a hostile global Git config,
and tools/port.py checks approval basis and builds/verifies an offline wheel with stdlib only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import core  # noqa: E402,F401


class HostileGlobalGitTest(unittest.TestCase):
    def test_check_and_suggest_pass_when_global_excludes_ignores_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            xdg = base / "xdg"
            (xdg / "git").mkdir(parents=True)
            home.mkdir()
            excludes = home / ".gitignore_global"
            excludes.write_text(".gitignore\n", encoding="utf-8")
            (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {excludes}\n", encoding="utf-8")
            (xdg / "git/ignore").write_text(".gitignore\n", encoding="utf-8")
            xml_out = base / "hostile.xml"

            env = {
                **os.environ,
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            env.pop("GIT_CONFIG_GLOBAL", None)
            proc = subprocess.run(
                [sys.executable, "-B", "src/verrun/unittest_junit.py", "--output", str(xml_out),
                 "tests/test_check.py", "tests/test_suggest.py"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            root = ET.parse(xml_out).getroot()
            tests = int(root.attrib["tests"])
            failures = int(root.attrib["failures"])
            errors = int(root.attrib["errors"])
            skipped = int(root.attrib["skipped"])
            self.assertGreater(tests, 0)
            self.assertEqual((failures, errors, skipped), (0, 0, 0))

    def test_port_tool_approval_basis_and_offline_wheel(self):
        port = ROOT / "tools/port.py"
        self.assertTrue(port.is_file(), "tools/port.py must exist")
        with tempfile.TemporaryDirectory() as tmp:
            out_json = Path(tmp) / "port.json"
            proc = subprocess.run(
                [sys.executable, "-B", str(port), "--repo", str(ROOT), "--base", "86ff617",
                 "--compare-ref", "86ff617", "--skip-tests", "--output", str(out_json)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(data["ok"])
            self.assertFalse(data["approval_basis"]["reapproval_required"])
            self.assertIn("nei", data["approval_basis"]["summary_no"])
            self.assertTrue(data["package"]["venv"]["ok"])
            self.assertEqual(data["package"]["venv"]["mismatches"], [])
            self.assertGreater(data["package"]["packaged_files"], 150)
            self.assertFalse(data["switch"]["performed"])


if __name__ == "__main__":
    unittest.main()
