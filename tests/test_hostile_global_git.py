"""Check and suggest must receive the whole fixture even when Git normally ignores .gitignore."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

sys.path.insert(1, str(ROOT / "packaging"))

from isolated_git import isolated_git
import verrun_port as port


class HostileGlobalGitTest(unittest.TestCase):
    def test_check_and_suggest_pass_when_global_excludes_ignores_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "hostile"
            home.mkdir()
            (home / "ignores").write_text(".gitignore\n")
            config = home / ".gitconfig"
            config.write_text('[core]\n\texcludesFile = "~/ignores"\n')
            repo = base / "calc"
            shutil.copytree(ROOT / "tests/fixtures/python-project", repo,
                            ignore=shutil.ignore_patterns("build", "__pycache__", "local"))

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo, text=True).splitlines()

            with patch.dict(os.environ, {"HOME": str(home), "GIT_CONFIG_GLOBAL": str(config),
                                         "GIT_CONFIG_NOSYSTEM": "1", "XDG_CONFIG_HOME": str(home / "xdg")}):
                git("init", "-q", "-b", "main")
                git("add", "-A")
                self.assertNotIn(".verrun/.gitignore", git("ls-files"))
                with isolated_git(base / "clean"):
                    git("add", "-A")
                    self.assertIn(".verrun/.gitignore", git("ls-files"))
                self.assertEqual(os.environ["GIT_CONFIG_GLOBAL"], str(config))

    def test_port_tool_approval_basis_and_offline_wheel(self):
        # No checkout or remote history is required, including in a self-hosted candidate.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            env = port.neutral_env(base / "home")
            source = port.read_approval_basis_from_src(ROOT / "src", env)
            same = port.compare_approval_basis(source, source)
            self.assertFalse(same["reapproval_required"])
            self.assertIn("nei", same["summary_no"])
            changed = {**source, "guarded": {**source["guarded"], "rules.py": "another version"}}
            self.assertEqual(port.compare_approval_basis(source, changed)["reasons"],
                             ["guarded:changed:rules.py"])

            wheel = port.build_offline_wheel(ROOT, base / "wheel")
            path = Path(wheel["wheel_path"])
            self.assertTrue(port.verify_wheel_record(path)["ok"])
            expected = {
                f.relative_to(ROOT / "src").as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                for f in (ROOT / "src/verrun").rglob("*")
                if f.is_file() and "__pycache__" not in f.parts and f.suffix not in {".pyc", ".pyo"}
            }
            self.assertGreater(len(expected), 150)
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(expected, {name: hashlib.sha256(archive.read(name)).hexdigest()
                                            for name in archive.namelist() if name.startswith("verrun/")})
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr("unlisted", b"extra")
            self.assertFalse(port.verify_wheel_record(path)["ok"])


if __name__ == "__main__":
    unittest.main()
