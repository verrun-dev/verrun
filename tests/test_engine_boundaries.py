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


class QualityEvidenceLines(unittest.TestCase):
    """What the final reviewer reads about one check, through the workflow's own entry points."""

    def line(self, record, checks=None):
        flow = SimpleNamespace(cfg={"quality": {"checks": checks or []}})
        return Workflow.gate_line(flow, record, checks is not None)

    def test_a_passed_check_names_its_versions_counts_and_report_groups(self):
        record = {"gate": "unit", "passed": True, "jdk": "21", "maven": "Apache Maven 3.9 (abc)", "tests": 5,
                  "reports": {"fast": {"tests": 2}, "slow": {"tests": 3}}}
        self.assertEqual(self.line(record), "unit · passed · JDK 21 · Apache Maven 3.9 · 5 tests, 0 failed · "
                                            "fast 2 tests · slow 3 tests")
        self.assertEqual(self.line({**record, "missing": True}).rsplit(" · ", 1)[1], "runtime marked unavailable")

    def test_a_check_that_did_not_run_gives_its_reason_before_any_count(self):
        self.assertEqual(self.line({"gate": "unit", "reason": "no runtime", "tests": 0}),
                         "unit · not run: no runtime · allowed by policy")
        # Neither the configuration nor a version field is read for a check that never started.
        unstarted = {"gate": "unit", "reason": "no runtime", "maven": 7, "jdk": object()}
        self.assertEqual(Workflow.gate_line(SimpleNamespace(), unstarted, True),
                         "unit · not run: no runtime · allowed by policy")

    def test_a_check_without_a_report_passes_on_its_exit_code_alone(self):
        record = {"gate": "lint", "reports": {}, "exit_code": 0}
        self.assertEqual(self.line(record, [{"name": "lint"}]), "lint · passed · exit code 0, no test report asked for")
        for refused in ({**record, "exit_code": 1}, {**record, "failures": 1}):
            with self.assertRaisesRegex(Blocked, "lint passed with missing or contradicting evidence"):
                self.line(refused, [{"name": "lint"}])
        with self.assertRaisesRegex(Blocked, "lint passed with missing or contradicting evidence"):
            self.line(record, [{"name": "lint", "output": "ok"}])

    def test_a_passed_check_is_refused_when_a_configured_report_group_is_absent_or_empty(self):
        checks = [{"name": "unit", "reports": {"fast": {}, "slow": {}}}]
        record = {"gate": "unit", "tests": 5, "reports": {"fast": {"tests": 5}}}
        for refused in (record, {**record, "reports": {"fast": {"tests": 5}, "slow": {"tests": 0}}},
                        {"gate": "unit", "tests": 0}, {"gate": "unit", "tests": 5, "skipped": 1}):
            with self.assertRaisesRegex(Blocked, "unit passed with missing or contradicting evidence"):
                self.line(refused, checks)

    def test_the_approved_red_names_the_marker_and_at_most_ten_failing_tests(self):
        flow = SimpleNamespace(task={"red_marker": "RED-1", "red_suite": "tests/test_a.py"})
        record = {"gate": "RED", "jdk": "21", "tests": 12, "failures": 12, "errors": 0,
                  "failure_details": [{"test": f"t{number}"} for number in range(12)] + [{"test": None}]}
        self.assertEqual(Workflow.red_line(flow, record),
                         "RED · expected failure verified · JDK 21 · 12 tests · 12 failures · 0 errors · "
                         "failures carry RED-1 in tests/test_a.py · failing: "
                         + ", ".join(f"t{number}" for number in range(10)) + " and 2 more")
        self.assertEqual(Workflow.red_line(SimpleNamespace(task={}), {"gate": "RED", "assertions": ["only"]}),
                         "RED · expected failure verified · failing: only")


class TaskStops(unittest.TestCase):
    """What a failed, refused or interrupted command does to the locked task: its stage, exit code and save."""

    def run_command(self, error, *, command="run", stage="IMPLEMENTATION", events=(), auto=None):
        state = Mock()
        flow = Mock(state=state, data={"delivery_stops": [], "stage": stage, "events": list(events)},
                    task={"id": "F001"}, rules_changed=None)
        state.move.side_effect = lambda moved, reason: flow.data.update(stage=moved)
        args = SimpleNamespace(command=command, automatic_run=auto, lessons=False)
        said, wrote = StringIO(), StringIO()
        with patch.object(main, "_execute_locked", side_effect=error), patch.object(main, "describe") as describe, \
                patch.object(main.live_status, "reporter", return_value=lambda: None), \
                patch.object(main.progress, "say", side_effect=lambda text: said.write(text + "\n")), \
                patch.object(main.progress, "say_panel", side_effect=lambda text, **_: said.write(text + "\n")), \
                patch.object(sys, "stderr", wrote), redirect_stdout(said):
            code = main._locked_command(flow, None, args, None, SimpleNamespace(session=[]), importing=False)
        self.assertEqual((flow.collect_runs.called, state.save.called), (True, True), "saved on the way out")
        moves = [call.args for call in state.move.call_args_list]
        return SimpleNamespace(code=code, moves=moves, said=said.getvalue(), wrote=wrote.getvalue(),
                               described=describe.called, flow=flow)

    def test_a_refusal_blocks_a_pause_waits_and_a_broken_process_fails(self):
        self.assertEqual(self.run_command(Blocked("no")).moves, [("BLOCKED", "no")])
        limit = self.run_command(main.LimitReached(3, 3))
        self.assertEqual(limit.moves, [("PAUSED", "Model call limit reached: 3 of 3 used")])
        self.assertIn("[VERRUN] Model call limit reached", limit.said)
        for kind, stage in (("timeout", "FAILED"), ("process_error", "FAILED"), ("quota", "BLOCKED")):
            done = self.run_command(main.ProcessFailure(kind, "down"))
            self.assertEqual((done.code, done.moves, done.described), (1, [(stage, f"down: {kind}")], True), kind)
            self.assertEqual("is out of quota" in done.said, kind == "quota")
            self.assertEqual(done.wrote, "", "the stop is shown by the task, not as a loose error")

    def test_a_refused_approval_lookup_or_finished_task_is_not_recorded_as_a_stop(self):
        for kept in (self.run_command(Blocked("no"), command="approve"),
                     self.run_command(main.SourceRequired("absent")),
                     self.run_command(Blocked("no"), stage="FINAL_APPROVAL_REQUIRED"),
                     self.run_command(Blocked("no"), stage="PLAN_APPROVAL_REQUIRED"),
                     self.run_command(Blocked("no"), stage="COMPLETED")):
            self.assertEqual((kept.code, kept.moves, kept.described), (1, [], False))
            self.assertRegex(kept.wrote, r"(no|absent)\n$")

    def test_a_stop_already_recorded_is_not_recorded_twice(self):
        self.assertEqual(self.run_command(Blocked("no"), stage="BLOCKED", events=[{}]).moves, [])
        self.assertEqual(self.run_command(Blocked("no"), stage="BLOCKED").moves, [("BLOCKED", "no")])

    def test_an_automatic_run_stops_for_a_person_unless_the_process_failed(self):
        auto = Mock(patch_delivery=False, person=False, limit=None)
        stopped = self.run_command(Blocked("no"), auto=auto)
        self.assertEqual((stopped.code, stopped.moves), (main.STOPPED, [("BLOCKED", "no")]))
        self.assertIn("Automatic run stopped for you: no", stopped.said)
        failed = self.run_command(main.ProcessFailure("timeout", "writer"), auto=auto)
        self.assertEqual((failed.code, failed.moves), (1, [("FAILED", "writer: timeout")]))
        self.assertNotIn("Automatic run stopped", failed.said)

    def test_an_interrupt_pauses_an_open_task_and_leaves_a_completed_one(self):
        paused = self.run_command(KeyboardInterrupt())
        self.assertEqual((paused.code, paused.moves, paused.described),
                         (130, [("PAUSED", "Interrupted by owner; saved checkpoint, rerun resume")], True))
        self.assertTrue(paused.flow.providers.cancel.set.called)
        self.assertEqual(self.run_command(KeyboardInterrupt(), stage="COMPLETED").moves, [])

    def test_a_missing_sign_in_names_its_provider_and_other_failures_none(self):
        failure = main.ProcessFailure("authentication", "writer")
        failure.provider = "codex"
        self.assertEqual(main.signed_out(failure), "codex")
        self.assertEqual(main.signed_out(main.SignInRequired("claude")), "claude")
        failure.kind = "quota"
        self.assertIsNone(main.signed_out(failure))
        self.assertIsNone(main.signed_out(Blocked("no")))


class ApprovalSummaryDeclines(unittest.TestCase):
    """A summary that cannot be held to its binding is not shown, so the caller declines the approval."""

    def summary(self, kind, binding, **flow):
        flow = Mock(task={"id": "F001"}, root=Path("/project"), **flow)
        with patch.object(views, "task_title", return_value="Title"), \
                patch.object(views, "command", side_effect=lambda flow, *parts, **_: " ".join(parts)):
            return flow, views.approval_summary(flow, kind, binding)

    def test_an_exported_diff_that_is_not_the_bound_one_gives_no_summary(self):
        data = {"exported_diff": {"sha256": "other", "path": "final.diff"}}
        flow, text = self.summary("final", {"exported_diff": "bound"}, data=data)
        self.assertIsNone(text)
        flow.read_artifact.assert_called_once_with(data["exported_diff"])

    def test_an_unreadable_exported_diff_stops_the_summary_with_its_own_refusal(self):
        data = {"exported_diff": {"sha256": "bound", "path": "final.diff"}}
        with self.assertRaisesRegex(Blocked, "unreadable"):
            self.summary("final", {"exported_diff": "bound"}, data=data,
                         read_artifact=Mock(side_effect=Blocked("unreadable")))

    def test_a_source_that_moved_since_the_binding_gives_no_new_baseline_summary(self):
        binding = {"source_fingerprint": "f", "baseline_commit": "c"}
        for current in ({"fingerprint": "moved", "commit": "c"}, {"fingerprint": "f", "commit": "moved"}):
            with patch.object(views, "identity", return_value=current):
                self.assertIsNone(self.summary("new source baseline", binding, data={})[1])

    def test_a_new_baseline_names_each_reason_and_the_model_calls_before_what_follows(self):
        binding = {"source_fingerprint": "f", "baseline_commit": "c" * 12, "policy_hash": "p", "task_hash": "new"}
        data = {"policy_hash": "p", "task_hash": "old", "baseline": {"commit": "c" * 12, "manifest": {}}}
        with patch.object(views, "identity", return_value={"fingerprint": "f", "commit": "c" * 12, "manifest": {}}):
            lines = views.approval_summary(Mock(task={"id": "F001", "title": "T"}, root=Path("/project"), data=data),
                                           "new source baseline", binding, calls=[]).split("\n")
        self.assertTrue(lines[0].startswith("New baseline approval · F001"))
        text = "\n".join(lines)
        self.assertIn("The specification changed.", text)
        self.assertNotIn("Git moved", text)
        self.assertLess(text.index("None are planned."), text.index("Planning starts from this baseline."))
        self.assertLess(text.index("Earlier scope, plan and final approvals"), text.index("None are planned."))


if __name__ == "__main__":
    unittest.main()
