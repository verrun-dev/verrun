"""Cheap candidate checks must fail closed before scheduling builds."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.providers import ProcessResult
from verrun.quality import Quality


class GreenPreflightTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        checks = [{"name": "BUILD"}, {"name": "FOLLOW", "needs": "BUILD"}, {"name": "OTHER"}]
        self.quality = Quality({"quality": {"diff": ["git", "diff", "--check"], "checks": checks,
                                           "java_versions": [], "build_directories": []}})
        self.quality.check = Mock(side_effect=lambda check, *_: {"gate": check["name"], "passed": True})
        self.quality.after = Mock(return_value=[{"gate": "FOLLOW", "passed": True}])
        self.probe = self.enterContext(patch("verrun.quality.java_runtimes", return_value={}))
        self.copy = self.enterContext(patch("verrun.quality.shutil.copytree", wraps=shutil.copytree))

    def run_diff(self, first):
        self.quality.process = Mock(side_effect=[
            (ProcessResult([], *first), {"gate": "DIFF-1"}),
            (ProcessResult([], 1, 0, "", ""), {"gate": "DIFF-2"})])
        return self.quality.green({}, self.root, self.root / "logs", self.root / "original", {"b", "a"})

    def test_collects_all_diffs_but_never_schedules_checks_after_a_failure(self):
        for first in ((1, 0, "trailing whitespace", ""), (1, 0, "", "fatal"), (2, 0, "", "")):
            with self.subTest(first=first):
                records = self.run_diff(first)
                self.assertEqual([(r["gate"], r["passed"]) for r in records[:2]],
                                 [("DIFF-1", False), ("DIFF-2", True)])
                self.assertEqual(records[2:], [{"gate": name, "passed": False, "reason": "DIFF-1 failed first"}
                                              for name in ("BUILD", "FOLLOW", "OTHER")])
                self.probe.assert_not_called()
                self.copy.assert_not_called()
                self.quality.check.assert_not_called()
                self.quality.after.assert_not_called()

    def test_clean_diff_still_runs_every_check(self):
        records = self.run_diff((0, 0, "", ""))
        self.assertEqual([r["gate"] for r in records if r["passed"]],
                         ["DIFF-1", "DIFF-2", "BUILD", "FOLLOW", "OTHER"])
