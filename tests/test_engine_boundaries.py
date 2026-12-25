"""Observable behavior at the boundaries between stages, commands and views."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main, views
from verrun.core import Blocked
from verrun.workflow import Workflow


class StageOrder(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        task = {"id": "F001", "directory": "task", "verification": "green", "test_files": ["test.py"]}
        state = Mock(data={"stage": "GREEN_VERIFICATION", "pipeline": "fast",
                           "edits": {"test.py": "tests"}, "set_aside": {"src.py": "implementation"}})
        self.flow = Workflow(Path(directory.name), {}, task, state, None, None)

    def test_preview_precedes_restoring_production_and_applying_approved_updates(self):
        flow, seen = self.flow, []

        def record(step):
            seen.append((step, sorted(flow.data["edits"])))

        flow.tests_before_implementation = lambda: record("preview")
        flow.state.save.side_effect = lambda: record("save")
        flow.use_test_updates = lambda: record("updates")
        flow.require_approved_test_lines = Mock(side_effect=Blocked("check approved lines"))
        with self.assertRaisesRegex(Blocked, "check approved lines"):
            flow.implement("GREEN_VERIFICATION")
        self.assertEqual(seen, [("preview", ["test.py"]), ("save", ["src.py", "test.py"]),
                                ("updates", ["src.py", "test.py"])])
        self.assertNotIn("set_aside", flow.data)

    def test_refused_preview_keeps_production_aside_for_resume(self):
        flow = self.flow
        flow.tests_before_implementation = Mock(side_effect=Blocked("no preview"))
        with self.assertRaisesRegex(Blocked, "no preview"):
            flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["edits"], {"test.py": "tests"})
        self.assertEqual(flow.data["set_aside"], {"src.py": "implementation"})
        flow.state.save.assert_not_called()

    def test_changed_candidate_is_refused_before_a_final_review_call(self):
        flow = self.flow
        flow.data["verified_candidate"] = "checked"
        flow.binding = Mock(return_value={"diff_hash": "changed"})
        flow.invoke = Mock()
        with self.assertRaisesRegex(Blocked, "Quality evidence is stale"):
            flow.implement("FINAL_REVIEW")
        flow.invoke.assert_not_called()


class Inspection(unittest.TestCase):
    def test_json_diff_shows_a_stale_baseline_without_opening_a_viewer(self):
        flow = Mock(task={"id": "F001"})
        flow.prepare.side_effect = Blocked("baseline changed")
        screen, output = Mock(), StringIO()
        diff = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n"
        with patch.object(views, "candidate", return_value={"diff": diff, "verified": False}), redirect_stdout(output):
            self.assertEqual(main.diff(flow, screen, SimpleNamespace(json=True)), 0)
        self.assertEqual(json.loads(output.getvalue()), {
            "id": "F001", "verified": False, "diff": diff, "attention": "baseline changed",
            "files": [{"path": "a.py", "added": 1, "removed": 1, "new": False}]})
        flow.prepare.assert_called_once_with(write=False)
        self.assertEqual(screen.mock_calls, [])

    def test_a_new_build_clears_missing_red_only_for_its_own_candidate(self):
        missing = {"candidate": "a", "gate": "RED-IN-GREEN", "passed": False, "evidence": "first"}
        other = {"candidate": "b", "gate": "unit", "passed": True, "evidence": "second"}
        data = {"gates": [missing, other]}
        self.assertEqual(views.gate_lines(views.latest_gates(data, "a").values()), ["RED-IN-GREEN failed"])
        data["gates"].append({**other, "candidate": "a", "tests": 5})
        self.assertEqual(views.gate_lines(views.latest_gates(data, "a").values()), ["unit passed (5 tests)"])

    def test_status_distinguishes_missing_reports_from_a_stale_failure(self):
        snapshot = {"outcome": "failed", "no_report": True, "stale": True}
        self.assertEqual(views.tests_first_text(snapshot), "failed: no test report (before the test correction)")
        self.assertEqual(views.tests_first_text({**snapshot, "not_passed": ["unsafe\nname"]}),
                         "failed: unsafe?name (before the test correction)")


if __name__ == "__main__":
    unittest.main()
