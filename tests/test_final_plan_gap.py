"""Explain the difference between a planned change and permission to touch a file."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.task_views import approvals


class FinalPlanGap(unittest.TestCase):
    def render(self, *, plan="current", diff="", standard=True):
        root = Path("/shop")
        flow = SimpleNamespace(root=root, state=SimpleNamespace(directory=root / "task"),
                               planned=lambda: standard, data={
            "exported_diff": {"path": "candidate.diff"}, "final_review": {"verdict": "APPROVED"},
            "edits": {"src/storage.py": "same as before"},
            "plan_files": {"plan_sha256": plan, "files": [
                {"path": "src/storage.py", "change": "modify"},
                {"path": "tests/test_storage.py", "change": "add_tests"},
                {"path": "src/outside.py", "change": "modify"}]}})
        binding = {"scope": {"implementation_files": ["src/storage.py", "src/optional.py"],
                             "test_files": ["tests/test_storage.py"]}, "diff_hash": "verified"}
        if standard:
            binding["plan_hash"] = "current"
        candidate = "--- a/tests/test_storage.py\n+++ b/tests/test_storage.py\n@@ -0,0 +1 @@\n+test\n"
        _, pairs = approvals.final(flow, binding, candidate + diff, [], command=lambda *_: "verrun diff F001",
                                   file_name=str, colour=False)
        return "\n".join(dict(pairs)["You approve"])

    def test_explicit_promise_missing_in_verified_diff(self):
        text = self.render()
        self.assertIn("Planned but unchanged", text)
        self.assertIn("src/storage.py", text)
        self.assertNotIn("src/optional.py", text)
        self.assertNotIn("src/outside.py", text)
        self.assertIn("verrun diff F001", text)

    def test_no_warning_after_real_edit_or_for_an_unrelated_plan(self):
        changed = "--- a/src/storage.py\n+++ b/src/storage.py\n@@ -1 +1 @@\n-old\n+new\n"
        for text in (self.render(diff=changed), self.render(plan="obsolete"), self.render(standard=False)):
            self.assertNotIn("Planned but unchanged", text)
