"""Group the controller's stop notes and check the next steps for synthetic verification stops."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import intake, main, metrics, views, workflow
from verrun.cli_commands import task_stops
from verrun.core import Blocked, State, load_config
from verrun.rules import RulesChanged


def reason(note):
    return metrics.stop_reason({"note": note})


BASELINE = ("UNITTEST also fails without this task's changes: the approved source does not build here, so no "
            "model was asked to correct the candidate.")
UPDATE_WAY = ". If an approved change of existing test lines is wrong, correct docs/specs/F001.md and run it again"
NEW = {
    "refinement_format": (
        "Invalid refinement title: a title is required",
        "Invalid refinement title: at most 60 characters on one line",
        "Refined specification is missing required sections (Goal, Acceptance criteria)",
    ),
    "refinement_scope": (
        "A ready specification requires concrete implementation scope",
        "Test and production scope must be separate",
        "Test and production scope must be separate: src/calc.py is not a source file in a test directory",
        "Test and production scope must be separate: notes.bin is neither a source file in a production "
        "directory nor writable documentation",
    ),
    "baseline_failed": (
        BASELINE,
        BASELINE + "\n  First failure: tests.test_calc.CalcTest.test_add\n  The build said: exit 1",
    ),
    "writer_no_changes": (
        "The writer proposed no file changes; its reasons are in runs/correct-1/report.md. A resume replays "
        "this saved answer: add --retry-agent to ask again.",
        "The implementation writer changed nothing and its report names none of the failing tests (test_add). "
        "Read runs/implement-1/report.md.",
    ),
    "review_evidence": (
        "Independent review requires more evidence. Inspect the latest local reports.",
        "Independent review requires more evidence. Inspect the latest local reports" + UPDATE_WAY,
        "Final review requires more evidence",
        "Final review requires more evidence" + UPDATE_WAY,
        "Final security review requires more evidence",
    ),
}


class StopCategoriesTest(unittest.TestCase):
    def test_each_controller_wording_gets_its_reason(self):
        for expected, notes in NEW.items():
            for note in notes:
                with self.subTest(note=note):
                    self.assertEqual(reason(note), expected)

    def test_the_wordings_are_the_ones_the_controller_raises(self):
        with self.assertRaises(Blocked) as refused:
            intake.clean_title("x" * 61)
        self.assertEqual(reason(str(refused.exception)), "refinement_format")
        with self.assertRaises(Blocked) as refused:
            intake.clean_title(None)
        self.assertEqual(reason(str(refused.exception)), "refinement_format")
        self.assertEqual(reason(workflow.EMPTY_IMPLEMENTATION), "refinement_scope")
        for note in NEW["refinement_format"][1:]:
            self.assertTrue(workflow.MISSING_SECTIONS.fullmatch(note) or workflow.TITLE_REFUSED.fullmatch(note))

    def test_earlier_reasons_are_unchanged_and_win(self):
        for note, expected in (
                ("Correction limit reached; inspect the evidence", "correction_limit"),
                ("RED assertion was not demonstrated after 2 attempts", "red_limit"),
                ("Plan revision limit reached", "plan_revision_limit"),
                ("Plan revision 2 needs approval", "plan_revision_approval"),
                ("Model call limit reached: 2 of 2 used", "model_call_limit"),
                ("Waiting for your yes to 2 extra calls", "extra_calls"),
                ("Interrupted by owner", "owner"), ("Requested from terminal", "owner"),
                ("Identity drift invalidated reviews and approvals", "baseline_changed"),
                ("src/a.py is outside the approved scope", "outside_scope"),
                ("src/a.py is not among the files of the plan", "outside_scope"),
                ("developer: quota", "quota"), ("refiner: timeout", "timeout"),
                # An older group that also fits one of the new wordings keeps the note.
                ("Test and production scope must be separate: docs/x is outside the approved scope",
                 "outside_scope"),
                ("Final review requires more evidence: quota", "quota"),
                (BASELINE + "\n  The build said: timeout", "timeout"),
                ("Correction limit reached. " + BASELINE, "correction_limit"),
        ):
            with self.subTest(note=note):
                self.assertEqual(reason(note), expected)

    def test_near_misses_stay_other(self):
        for note in (
                "private text",
                "The refiner said: Invalid refinement title: too long",
                "Refined specification is missing required sections",
                "A ready specification needs concrete implementation scope",
                "Security work requires independent adversarial tests",
                "the writer proposed no file changes; see the report",
                "The writer proposed no file changes for the other findings",
                "The implementation writer changed nothing",
                "Review requires more evidence",
                "Final review requires changes",
                "UNITTEST also fails without this task's changes",
                "The build failed\n  The build said: " + BASELINE,
        ):
            with self.subTest(note=note):
                self.assertEqual(reason(note), "other")

    def test_missing_notes_and_the_returned_values_are_fixed_labels(self):
        for note in (None, "", "   ", 5):
            self.assertEqual(reason(note), "not_recorded")
        self.assertEqual(metrics.stop_reason({}), "not_recorded")
        self.assertEqual([name for name, _ in metrics.STATIC_STOPS],
                         ["refinement_format", "refinement_scope", "writer_no_changes", "review_evidence"])
        for notes in NEW.values():
            for note in notes:
                self.assertRegex(reason(note), r"\A[a-z_]+\Z")


class CheckAdviceTest(unittest.TestCase):
    def test_changing_a_report_requires_a_new_baseline_and_keeps_the_candidate(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "bug"}
        state = State(root / ".verrun/local/F001", task)
        state.data.update(stage="REFINED", refinement={
            "outcome": "ready", "risk": "low", "verification": "green", "paths": [],
            "test_files": ["tests/test_add.py"], "implementation_files": ["src/add.py"]})
        providers, checks = Mock(spec=["invoke"]), Mock(spec=["green"])
        flow = workflow.Workflow(root, cfg, task, state, providers, checks)
        flow.spec_path.parent.mkdir(parents=True)
        flow.spec_path.write_text("Add two numbers")
        source = {"commit": "base", "fingerprint": "original", "manifest": {}}
        self.enterContext(patch.object(flow, "checked_source", return_value=source))
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        edits = {"src/add.py": "def add(a, b): return a + b\n", "tests/test_add.py": "assert add(1, 2) == 3\n"}
        state.data.update(stage="GREEN_VERIFICATION", edits=dict(edits))
        task_stops.record_failure(flow, "run", Blocked("Missing report group", code="configuration_required"))
        flow.auto_flags = lambda: ["--auto", "--max-calls", "8"]
        step = views.next_step(flow)
        self.assertEqual(step["commands"], ["./verrun approve F001 --baseline"])
        self.assertIn("new baseline", step["text"])
        self.assertIn("saved answers", step["text"])
        self.assertNotIn("resume", step["text"].lower())

        cfg["quality"]["checks"][0]["reports"]["tests"] = "build/reports/TEST-*.xml"
        args = SimpleNamespace(command="resume", automatic_run=False)
        with self.assertRaises(RulesChanged):
            main._execute_locked(flow, None, args, root / ".verrun/local", None, None)
        self.assertEqual((state.data["stage"], state.data["edits"]), ("BLOCKED", edits))
        providers.invoke.assert_not_called()
        checks.green.assert_not_called()

    def step(self, code, stage="GREEN_VERIFICATION"):
        data = {"stage": "BLOCKED", "resume_stage": stage,
                "events": [{"from": stage, "to": "BLOCKED", "code": code, "note": "Stopped"}]}
        flow = SimpleNamespace(task={"id": "F042"}, data=data, auto_flags=lambda: ["--auto", "--max-calls", "8"])
        return views.following(flow, None)

    def test_resuming_with_unchanged_rules_keeps_flags_and_names_the_alternative_if_checks_change(self):
        for code in ("missing_evidence", "environment_failure"):
            with self.subTest(code=code):
                step = self.step(code)
                self.assertEqual(step["commands"], ["./verrun resume F042 --auto --max-calls 8"])
                self.assertIn("outside the project rules", step["text"])
                self.assertIn("./verrun approve F042 --baseline", step["text"])
                self.assertIn("build checks first", step["text"])
                self.assertIn("may call a model", step["text"])
                self.assertEqual("build-only" in step["text"], code == "missing_evidence")

    def test_before_refinement_there_is_no_baseline_to_approve(self):
        step = self.step("configuration_required", "BACKLOG")
        self.assertEqual(step["commands"], ["./verrun refine F042"])
        self.assertIn("[quality]", step["text"])
        self.assertNotIn("baseline", step["text"])

    def test_a_writer_checkpoint_does_not_promise_to_start_with_a_build(self):
        step = self.step("environment_failure", "TEST_IMPLEMENTATION")
        self.assertNotIn("build checks first", step["text"])
        self.assertIn("may call a model", step["text"])


if __name__ == "__main__":
    unittest.main()
