"""Local diagnostics use only saved state, never a live agent or a build."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked
from verrun.workflow import Workflow


class DebugReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        local = self.root / ".verrun/local"
        intake = local / "tasks/F001"
        intake.mkdir(parents=True)
        (intake / "intake.json").write_text(json.dumps(dict(id="F001", kind="bug", title="PRIVATE")))
        shutil.copyfile(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml",
                        self.root / ".verrun/verrun.toml")
        self.state = local / "F001/state.json"
        self.state.parent.mkdir()
        self.saved = dict(task_id="F001", stage="BLOCKED", resume_stage="FINAL_REVIEW", pipeline="standard",
                          refinement=dict(verification="red", test_files=["PRIVATE"]),
                          events=[dict(to="BLOCKED", **{"from": "FINAL_REVIEW"},
                                       note="Model call limit reached: PRIVATE")],
                          gates=[dict(gate="PRIVATE", passed=True, tests=7, failures=0, errors=0, skipped=0),
                                 dict(gate="DIFF-1", passed=True)],
                          corrections=2, runs=[dict(engine="a" * 12, report="PRIVATE")],
                          finding_registry={"final": {"code_reviewer": {"entries": [
                              dict(status="open", id="CR-002", text="PRIVATE"),
                              dict(status="resolved", id="CR-001"), dict(status="open", id="PRIVATE")]}}})
        self.enterContext(patch.object(app, "flow_for", side_effect=AssertionError("Unexpected workflow")))
        self.enterContext(patch.object(app.State, "lock", side_effect=AssertionError("Unexpected lock")))

    def call(self, *flags):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = app.main(["report", "F001", "--debug", *flags], self.root)
        self.assertEqual(code, 0, err.getvalue())
        self.assertNotIn("PRIVATE", out.getvalue() + err.getvalue())
        return out.getvalue()

    def test_bounded_read_only_snapshot(self):
        self.saved["events"] = [dict(to="IMPLEMENTATION", note="PRIVATE")] * 30 + self.saved["events"]
        self.state.write_text(json.dumps(self.saved))
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        data = json.loads(self.call("--json"))
        self.assertEqual(data["stop"], "model_call_limit")
        self.assertEqual(data["resume_stage"], "FINAL_REVIEW")
        self.assertEqual(data["open_findings"], ["final/CR-002"])
        self.assertEqual(data["last_test_gate"]["tests"], 7)
        self.assertEqual(data["model_calls"], 1)
        self.assertEqual(data["last_call_engine"], "a" * 12)
        self.assertLessEqual(len(data["recent_stages"]), 8)
        text = self.call()
        for term in ("CR-002", "model_call_limit", "FINAL_REVIEW", "7 tests", "status F001"):
            self.assertIn(term, text)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_paused_task_counts_new_calls_before_the_next_status_refresh(self):
        self.saved.update(stage="PAUSED", runs=[])
        self.state.write_text(json.dumps(self.saved))
        for i, name in enumerate(("tests-tester-093bcf04", "implement-developer-912ab3f4",
                                  "final-review-code_reviewer-111abc12"), 1):
            path = self.state.parent / name
            path.mkdir()
            result = path / "result.json"
            result.write_text(json.dumps(dict(engine=str(i) * 12, error="PRIVATE", at=f"2026-01-01T00:00:0{i}Z")))
            os.utime(result, (10 - i, 10 - i))
        (self.state.parent / "zzz-symlink").symlink_to(path)
        data = json.loads(self.call("--json"))
        self.assertEqual(data["model_calls"], 3)
        self.assertEqual(data["last_call_engine"], "3" * 12)
        self.assertIn("last call " + "3" * 12, self.call())

    def test_collect_runs_uses_completion_time_then_mtime_and_name(self):
        for label, second, stamp in (("tests-tester-b0000000", 1, 50), ("implement-developer-c0000000", 2, 10),
                                    ("review-reviewer-a0000000", 2, 9), ("final-review-reviewer-a0000000", 2, 10)):
            folder = self.state.parent / label
            folder.mkdir()
            result = folder / "result.json"
            result.write_text(json.dumps(dict(stage=label.split("-")[0], finished_at=f"2026-01-01T00:00:0{second}Z")))
            os.utime(result, (stamp, stamp))
        flow = SimpleNamespace(state=SimpleNamespace(directory=self.state.parent), data={})
        Workflow.collect_runs(flow)
        self.assertEqual([row["stage"] for row in flow.data["runs"]], ["tests", "review", "final", "implement"])

    def test_historical_saved_runs_may_be_in_directory_order(self):
        self.saved.update(runs=[dict(engine="b" * 12, started_at="2026-01-01T10:00:00Z"),
                                dict(engine="a" * 12, started_at="2026-01-01T10:30:00+01:00")])
        self.state.write_text(json.dumps(self.saved))
        self.assertEqual(json.loads(self.call("--json"))["last_call_engine"], "b" * 12)

    def test_current_scope_request_is_distinct_from_a_past_stop(self):
        self.saved.update(pending_scope={"reason": "PRIVATE"}, runs=[], gates=[])
        self.state.write_text(json.dumps(self.saved))
        self.assertTrue(json.loads(self.call("--json"))["pending_scope"])
        self.assertIn("approve F001", self.call())
        self.state.write_text(json.dumps(dict(task_id="F001", stage="COMPLETED", events=self.saved["events"])))
        data = json.loads(self.call("--json"))
        self.assertIsNone(data["stop"])
        self.assertIsNone(data["last_test_gate"])
        self.assertIsNone(data["model_calls"])

    def test_arbitrary_text_and_non_numeric_test_counts_never_reach_output(self):
        self.saved.update(pipeline="PRIVATE", runs=[dict(engine="PRIVATE")],
                          gates=[dict(tests="PRIVATE")], events=[dict(to="PRIVATE", note="PRIVATE")])
        self.state.write_text(json.dumps(self.saved))
        self.assertIsNone(json.loads(self.call("--json"))["last_test_gate"])
        self.call()

    def test_missing_mismatched_corrupt_and_linked_state_are_refused(self):
        for contents in (None, '{"task_id":"F002"}', 'PRIVATE', '{"task_id":"F001","stage":"PRIVATE"}'):
            if contents:
                self.state.write_text(contents)
            with self.assertRaises(Blocked) as error:
                self.call("--json")
            self.assertNotIn("PRIVATE", str(error.exception))
        self.state.unlink()
        self.state.symlink_to(self.root / ".verrun/verrun.toml")
        with self.assertRaises(Blocked):
            self.call()

    def test_report_modes_are_exclusive(self):
        for args in (["report", "--debug"], ["report", "--debug", "--stats"],
                     ["report", "F001", "--debug", "--compare-commit", "HEAD"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                app.main(args, self.root)
            self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
