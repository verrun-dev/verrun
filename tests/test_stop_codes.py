"""Regression tests for stable stop codes, cause + single action advice, and views/workflow decoupling."""
from pathlib import Path
import re
import shlex
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import stop_notes, views
from verrun.cli_commands import task_stops
from verrun.kernel.errors import Blocked, require
from verrun.policy.candidate import candidate_digest
from verrun.providers import ProcessFailure, SignInRequired
from verrun.task_views import next_steps, stop_decisions


class FakeState:
    def __init__(self, stage="IMPLEMENTATION"):
        self.data = {"stage": stage, "events": []}
        self.saved = 0

    def move(self, stage, note):
        self.data["events"].append({"from": self.data["stage"], "to": stage, "note": note})
        self.data["stage"] = stage

    def save(self):
        self.saved += 1


def make_flow(stage="IMPLEMENTATION"):
    state = FakeState(stage)
    return SimpleNamespace(data=state.data, state=state, providers=SimpleNamespace(cancel=SimpleNamespace(set=lambda: None)),
                           task={"id": "F001"}, rules_changed=None)


class BlockedCodeTest(unittest.TestCase):
    def test_blocked_and_require_carry_optional_code(self):
        default = Blocked("plain stop")
        self.assertIsNone(default.code)
        coded = Blocked("missing config", code="configuration_required")
        self.assertEqual((str(coded), coded.code), ("missing config", "configuration_required"))
        with self.assertRaises(Blocked) as ctx:
            require(False, "no proof", code="missing_evidence")
        self.assertEqual((str(ctx.exception), ctx.exception.code), ("no proof", "missing_evidence"))

    def test_task_stops_persists_event_code_for_failures_and_owner_stops(self):
        flow = make_flow("GREEN_VERIFICATION")
        stopped = task_stops.record_failure(
            flow, "run", Blocked("CONFIGURATION_REQUIRED: missing report", code="configuration_required")
        )
        self.assertTrue(stopped)
        self.assertEqual(flow.data["events"][-1]["code"], "configuration_required")

        plain = make_flow("GREEN_VERIFICATION")
        task_stops.record_failure(plain, "run", Blocked("generic failure"))
        self.assertNotIn("code", plain.data["events"][-1])

        timed_out = make_flow("IMPLEMENTATION")
        task_stops.record_failure(timed_out, "run", ProcessFailure("timeout", "developer"))
        self.assertEqual(timed_out.data["events"][-1]["code"], "timeout")

        signed_out = make_flow("PLANNING")
        task_stops.record_failure(signed_out, "run", SignInRequired("codex"))
        self.assertEqual(signed_out.data["events"][-1]["code"], "authentication")

        paused = make_flow("IMPLEMENTATION")
        task_stops.request_stop(paused, "pause")
        self.assertEqual(paused.data["events"][-1]["code"], "owner")

        interrupted = make_flow("IMPLEMENTATION")
        task_stops.record_interrupt(interrupted)
        self.assertEqual(interrupted.data["events"][-1]["code"], "owner")


class StopReasonCodeFirstTest(unittest.TestCase):
    def test_event_code_wins_over_note_text_and_old_notes_still_fall_back(self):
        self.assertEqual(stop_notes.stop_reason({"code": "configuration_required", "note": "custom"}),
                         "configuration_required")
        self.assertEqual(stop_notes.stop_reason({"code": "missing_evidence"}), "missing_evidence")
        # Legacy state.json fallback without "code"
        for note, expected in (
            ("CONFIGURATION_REQUIRED: foo.py needs integration evidence", "configuration_required"),
            ("MISSING_EVIDENCE: GREEN did not confirm a new test method", "missing_evidence"),
            ("GREEN did not run and pass every test that failed in RED. Missing: test_a", "missing_evidence"),
            ("ENVIRONMENT_FAILURE: Docker or Testcontainers is unavailable", "environment_failure"),
            ("A required Java runtime is unavailable", "environment_failure"),
            ("Build environment or dependency resolution is blocked; inspect local evidence", "environment_failure"),
            ("RED could not run: build environment or dependency resolution is blocked", "environment_failure"),
            ("Characterisation checks need every configured build runtime", "environment_failure"),
            ("Deliverable fields or task/input hashes differ", "invalid_model_answer"),
            ("Invalid agent verdict for this assignment", "invalid_model_answer"),
            ("Missing agent report", "invalid_model_answer"),
            ("Agent returned invalid report payload", "invalid_model_answer"),
            ("Completely unknown private stop", "other"),
        ):
            with self.subTest(note=note):
                self.assertEqual(stop_notes.stop_reason({"note": note}), expected)


class ClientStopCodeAndSingleActionTest(unittest.TestCase):
    def _step(self, stop):
        cmd = lambda verb, *extra, live=False: " ".join(["./verrun", verb, "F001", *extra])
        return next_steps.following_step(
            stop,
            cmd=cmd,
            baseline_fn=lambda: {"text": "baseline", "commands": [cmd("approve", "--baseline")]},
            quota_fn=lambda: {"text": "quota", "commands": [cmd("status")]},
            raise_fn=lambda hint: {"text": "raise", "commands": [cmd("resume", "--auto", "--max-calls", "N")]},
            limit_fn=lambda: {"text": "limit", "commands": [cmd("diff")]},
            retry_fn=lambda s: {"text": "retry", "commands": [cmd("resume", "--retry-agent")]},
            stage_fn=lambda: {"text": "stage", "commands": [cmd("run")]},
            planned_fn=lambda: "standard",
        )

    def test_specific_codes_expose_stable_code_cause_and_single_action(self):
        cases = (
            ("configuration_required", "CONFIGURATION_REQUIRED: bad check", "--baseline"),
            ("missing_evidence", "MISSING_EVIDENCE: report absent", "resume"),
            ("environment_failure", "ENVIRONMENT_FAILURE: docker down", "resume"),
            ("invalid_model_answer", "Missing agent report", "--retry-agent"),
            ("baseline_failed", "UNITTEST also fails without this task's changes: the approved source does not build here", "resume"),
            ("outside_scope", "src/x.py is outside the approved scope", "--baseline"),
            ("review_evidence", "Independent review requires more evidence", "report"),
            ("model_unavailable", "codex: model_unavailable", "resume"),
            ("authentication", "codex: authentication", "resume"),
            ("permission", "codex: permission", "resume"),
        )
        for code, note, expected_fragment in cases:
            with self.subTest(code=code):
                stop = stop_decisions.Stop("BLOCKED", "GREEN_VERIFICATION", note, "F001", event_code=code)
                self.assertEqual(stop_decisions.stop_code(stop), code)
                step = self._step(stop)
                self.assertEqual(len(step["commands"]), 1, f"{code} should offer one concrete command")
                self.assertIn(expected_fragment, step["commands"][0])
                self.assertTrue(step["text"].strip())
                self.assertNotEqual(step["text"], "Fix what stopped it, then continue from the saved checkpoint.")

    def test_no_code_the_engine_stops_with_ends_in_general_advice(self):
        source = Path(next_steps.__file__).resolve().parents[1]
        found = {code for path in source.rglob("*.py") for code in re.findall(r'\bcode="([a-z_]+)"', path.read_text())}
        self.assertIn("review_evidence", found)
        # These stop at a limit or a question of their own, or before a task exists.
        found -= {"correction_limit", "model_call_limit", "extra_calls", "owner", "composition_refused"}
        for code in sorted(found | {"timeout", "process_error"}):
            with self.subTest(code=code):
                step = self._step(stop_decisions.Stop("BLOCKED", "GREEN_VERIFICATION", "Stopped", "F001", event_code=code))
                self.assertNotIn("Fix what stopped it", step["text"])
                self.assertNotEqual(step["text"], "stage")

    def test_plan_input_errors_point_to_the_request_instead_of_repeating_a_model_call(self):
        for code, detail in (("milestone_order", "earlier milestone"), ("feature_note_replaced", "CHANGELOG.md")):
            for stage in ("BACKLOG", "GREEN_VERIFICATION"):
                with self.subTest(code=code, stage=stage):
                    step = self._step(stop_decisions.Stop("BLOCKED", stage, "Stopped", "F001", event_code=code))
                    self.assertIn(detail, step["text"])
                    self.assertEqual(step["commands"], ["./verrun show F001"])

    def test_a_coded_stop_before_refinement_names_its_cause(self):
        stop = stop_decisions.Stop("BLOCKED", "BACKLOG", "Stopped", "F001", event_code="environment_failure")
        step = self._step(stop)
        self.assertEqual(step["text"], "Restore the required build runtime, Docker or JDK, then refine the request "
                                       "against the repository (one model call).")
        self.assertEqual(step["commands"], ["./verrun refine F001"])

    def test_missing_review_evidence_offers_the_owner_a_decision_only_where_approve_takes_it(self):
        stop = Mock(stage="BLOCKED", resume_stage="FINAL_REVIEW", event_code="review_evidence",
                    reason="Final review requires more evidence", task_id="F001", hand_delivered=False, drift=False,
                    pending_scope=False, attention=None, limit=None, budget=None, plan_step=None,
                    unknown_outcome=False, test_feedback_status=None, saved_missing_title=False)
        for eligible, expected in ((True, ["./verrun report F001", "./verrun approve F001"]),
                                   (False, ["./verrun report F001"])):
            with self.subTest(eligible=eligible):
                stop.owner_evidence = eligible
                step = self._step(stop)
                self.assertEqual(step["commands"], expected)
                self.assertEqual("without a model call" in step["text"], eligible)

    def test_legacy_note_without_event_code_still_produces_specific_stop_code(self):
        stop = stop_decisions.Stop("BLOCKED", "GREEN_VERIFICATION", "CONFIGURATION_REQUIRED: missing check", "F001")
        self.assertEqual(stop_decisions.stop_code(stop), "configuration_required")


class NewTestFeedbackAdviceTest(unittest.TestCase):
    path = "shop-dsl/src/test/kotlin/Edge.kt"

    def setUp(self):
        self.flow = make_flow("BLOCKED")
        self.flow.auto_flags = lambda: ["--auto", "--max-calls", "8", "--ask-at", "final"]
        self.data = self.flow.data
        self.data.update(
            resume_stage="TEST_IMPLEMENTATION", red_feedback="Earlier private correction",
            baseline={"fingerprint": "approved", "manifest": {}},
            refinement={"verification": "green", "test_files": [self.path]},
            edits={self.path: "class Edge"}, gates=[{"gate": "TESTS-BEFORE-IMPLEMENTATION"}],
            events=[{"from": "TEST_IMPLEMENTATION", "to": "BLOCKED", "note": "Stopped", "code": "red_limit"}],
        )

    def command(self):
        step = views.following(self.flow, None)
        self.assertNotIn(self.data["red_feedback"], str(step))
        command, = step["commands"]
        return shlex.split(command)[1:]

    def test_one_quoted_observation_template_keeps_the_budget_and_pending_checkpoint(self):
        expected = ["resume", "F001", "--retry-agent", "--test-feedback",
                    "Describe the expected behavior here", "--auto", "--max-calls", "8", "--ask-at", "final"]
        self.assertEqual(self.command(), expected)
        self.data["events"][0].pop("code")
        self.data["events"][0]["note"] = "GREEN test proposal rejected after 2 test correction(s)."
        self.assertEqual(self.command(), expected)

    def test_feedback_for_this_candidate_only_is_replaced_by_inspection(self):
        self.data["runs"] = [{"test_feedback_for": candidate_digest(self.data)}]
        self.assertEqual(self.command(), ["worktree", "F001"])
        self.data["edits"][self.path] = "class Revised"
        self.assertIn("--test-feedback", self.command())

    def test_no_feedback_for_an_ineligible_checkpoint_or_unknown_call(self):
        for overrides in (
            {"refinement": {"verification": "red", "test_files": [self.path]}},
            {"baseline": {"fingerprint": "approved"}},
            {"baseline": {"fingerprint": "approved", "manifest": {self.path: {"kind": "F"}}}},
            {"edits": {"other.kt": "class Other"}},
            {"gates": [{"gate": "GREEN"}]},
            {"corrections": 1},
            {"runs": [{"unfinished": True}]},
            {"events": [dict(self.data["events"][0], code="authentication")]},
        ):
            with self.subTest(overrides=overrides):
                self.flow.data = {**self.data, **overrides}
                self.assertNotIn("--test-feedback", self.command())


class ViewsImportDecouplingTest(unittest.TestCase):
    def test_importing_views_does_not_import_workflow(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             f"import sys; sys.path.insert(0, {str(SRC)!r}); import verrun.views; "
             "assert 'verrun.workflow' not in sys.modules, 'verrun.workflow was imported by verrun.views'"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
