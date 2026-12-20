"""Local diagnostics use only saved state, never a live agent or a build."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked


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
        for i in (1, 2):
            path = self.state.parent / f"00{i}-refine"
            path.mkdir()
            (path / "result.json").write_text(json.dumps(dict(engine=str(i) * 12, error="PRIVATE")))
        (self.state.parent / "003-symlink").symlink_to(path)
        data = json.loads(self.call("--json"))
        self.assertEqual(data["model_calls"], 2)
        self.assertEqual(data["last_call_engine"], "2" * 12)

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
