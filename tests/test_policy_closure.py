"""Project setup is independent of approval, shared source readers are not."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import initialize, rules


class ApprovalClosureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.copy = Path(tmp.name).resolve() / "verrun"
        shutil.copytree(rules.CONTROLLER, self.copy, ignore=shutil.ignore_patterns("__pycache__"))

    def test_shared_readers_remain_guarded_even_when_onboarding_is_not(self):
        before = rules.guarded_sources(self.copy)
        self.assertTrue(set(rules.GUARDED) <= before.keys())
        self.assertIn("proposal_runtime.py", before)
        self.assertIn("source_reading.py", before)
        from verrun import source_reading
        for name in ("LIMITS", "readable", "text_of"):
            self.assertIs(getattr(initialize, name), getattr(source_reading, name))
        for name in ("initialize.py", "onboarding.py", "ui.py", "display.py"):
            self.assertNotIn(name, before)
            with (self.copy / name).open("ab") as stream:
                stream.write(b"\n# format change\n")
        self.assertEqual(rules.guarded_sources(self.copy), before)
        with (self.copy / "source_reading.py").open("ab") as stream:
            stream.write(b"\n# source policy change\n")
        after = rules.guarded_sources(self.copy)
        self.assertNotEqual(after["source_reading.py"], before["source_reading.py"])

    def test_discovery_excludes_hidden_caches_and_preserves_explicit_exceptions(self):
        for name in (".git", ".hg", ".svn", ".venv", ".tox", ".nox", ".mypy_cache", ".pytest_cache",
                     ".ruff_cache", ".gradle", ".idea", ".vscode", ".next", ".cache", ".eggs",
                     "build", "node_modules", "target"):
            with self.subTest(name=name):
                self.assertFalse(initialize.readable(f"module/{name}/demo.py"))
        self.assertTrue(initialize.readable(".github/workflows/build.yml"))
        self.assertTrue(initialize.readable(".config/nextest.toml"))
        self.assertFalse(initialize.readable(".config/other.toml"))

    def test_restoring_a_local_import_restores_the_dependency(self):
        self.assertNotIn("initialize.py", rules.guarded_sources(self.copy))
        with (self.copy / "proposal_runtime.py").open("a") as stream:
            stream.write("\ndef hidden_dependency():\n    from .initialize import LIMITS\n")
        self.assertIn("initialize.py", rules.guarded_sources(self.copy))
