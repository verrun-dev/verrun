"""Negative and positive regression tests for Stage C bounded self-repair via continuation_decision."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import main as app
from verrun.core import Blocked, State, load_config
from verrun.providers import ProcessFailure, ProcessResult, SignInRequired
from verrun.quality import new_test_methods
from verrun.task_views import stop_decisions as sd
from verrun.workflow import Workflow
import test_auto_run as autorun
import test_fast_flow as fast
import test_verrun as legacy


class HardInterruptionBarrierTest(unittest.TestCase):
    def test_timeouts_process_errors_and_unknown_outcome_never_retry(self):
        cases = (
            (sd.Stop("FAILED", "IMPLEMENTATION", "CODEX/developer: timeout", failure_origin="provider"),
             "provider_timeout_requires_owner"),
            (sd.Stop("FAILED", "PLAN_REVIEW",
                     "Independent reviews failed: architect, tester: CLAUDE/architect: timeout",
                     failure_origin="provider"),
             "provider_timeout_requires_owner"),
            (sd.Stop("FAILED", "GREEN_VERIFICATION", "UNITTEST: timeout", failure_origin="build"),
             "build_timeout_requires_owner"),
            (sd.Stop("FAILED", "IMPLEMENTATION", "timeout", failure_origin="unknown"),
             "unidentified_timeout_requires_owner"),
            (sd.Stop("FAILED", "IMPLEMENTATION", "CODEX/developer: process_error"),
             "process_error_requires_owner"),
            (sd.Stop("PAUSED", "IMPLEMENTATION", "Interrupted", unknown_outcome=True),
             "unknown_outcome_requires_owner"),
            (sd.Stop("BLOCKED", "PLANNING", "Missing agent report",
                     event_code="invalid_model_answer", unknown_outcome=True),
             "unknown_outcome_requires_owner"),
        )
        for stop, expected in cases:
            with self.subTest(stop=stop):
                d = sd.continuation_decision(
                    stop,
                    calls_remaining_in_allowance=10,
                    preapproved_extra_calls=10,
                    calls_needed=1,
                )
                self.assertEqual((d.category, d.action, d.condition), ("owner_required", None, expected))

    def test_hard_stop_code_cannot_be_overridden_by_retryable_note(self):
        for code in ("unknown_outcome", "cancelled", "process_error", "timeout", "owner",
                     "environment_failure", "configuration_required", "baseline_failed"):
            with self.subTest(code=code):
                stop = sd.Stop("BLOCKED", "REFINING", "Invalid repository path", event_code=code)
                decision = sd.continuation_decision(stop, preapproved_extra_calls=5)
                self.assertEqual((decision.category, decision.action), ("owner_required", None))

    def test_environment_config_baseline_and_mandatory_integration_never_retry(self):
        cases = (
            sd.Stop("BLOCKED", "GREEN_VERIFICATION", "ENVIRONMENT_FAILURE: Docker unavailable",
                    event_code="environment_failure"),
            sd.Stop("BLOCKED", "GREEN_VERIFICATION", "CONFIGURATION_REQUIRED: missing failsafe report",
                    event_code="configuration_required"),
            sd.Stop("BLOCKED", "GREEN_VERIFICATION", "UNITTEST also fails without this task's changes: ...",
                    event_code="baseline_failed"),
            sd.Stop("BLOCKED", "GREEN_VERIFICATION",
                    "MISSING_EVIDENCE: integration report was missing for V2__x.sql",
                    event_code="missing_evidence"),
            sd.Stop("BLOCKED", "GREEN_VERIFICATION",
                    "GREEN did not run and pass every test that failed in RED. Missing: test_a",
                    event_code="missing_evidence"),
            sd.Stop("BLOCKED", "GREEN_VERIFICATION",
                    "MISSING_EVIDENCE: GREEN did not run the updated test in tests/t.py: T.test_old",
                    event_code="missing_evidence"),
        )
        for stop in cases:
            with self.subTest(reason=stop.reason):
                self.assertFalse(sd.is_new_test_missing_evidence(stop.reason))
                d = sd.continuation_decision(
                    stop,
                    calls_remaining_in_allowance=10,
                    preapproved_extra_calls=10,
                    calls_needed=2,
                )
                self.assertEqual((d.category, d.action), ("owner_required", None))

    def test_new_test_missing_evidence_is_recognised_specifically(self):
        for note in (
            "MISSING_EVIDENCE: no new test method confirmed for src/test/java/A.java (IT-unit). Check class discovery.",
            "MISSING_EVIDENCE: GREEN did not confirm the new test method demo.A.check in module m, report group g (A.java).",
            "MISSING_EVIDENCE: GREEN did not confirm a new test method in tests/test_a.py: T.test_new",
            "MISSING_EVIDENCE: GREEN did not confirm any executed new test in tests/test_a.py. Check test discovery.",
            "MISSING_EVIDENCE: GREEN did not confirm a new test method for the proposed tests. Check test discovery.",
        ):
            with self.subTest(note=note):
                self.assertTrue(sd.is_new_test_missing_evidence(note))
                d = sd.continuation_decision(
                    sd.Stop("BLOCKED", "GREEN_VERIFICATION", note, event_code="missing_evidence"),
                    calls_remaining_in_allowance=0,
                    preapproved_extra_calls=2,
                    calls_needed=2,
                )
                self.assertEqual((d.category, d.action),
                                 ("preapproved_budget", "correct_new_test_evidence_with_preapproved_calls"))

    def test_invalid_model_answer_only_retries_planner_and_reviewer_stages(self):
        for stage in ("PLANNING", "CHANGES_REQUIRED", "PLAN_READY", "PLAN_REVIEW", "FINAL_REVIEW"):
            with self.subTest(stage=stage):
                d = sd.continuation_decision(
                    sd.Stop("BLOCKED", stage, "Missing agent report", event_code="invalid_model_answer"),
                    calls_remaining_in_allowance=1,
                    calls_needed=1,
                )
                self.assertEqual((d.category, d.action), ("autonomous", "retry_invalid_answer_once"))
        # Writers already have 1 + max_correction_iterations rejected-edit attempts.
        for stage in ("IMPLEMENTATION", "TEST_IMPLEMENTATION"):
            with self.subTest(stage=stage):
                d = sd.continuation_decision(
                    sd.Stop("BLOCKED", stage, "Missing agent report", event_code="invalid_model_answer"),
                    calls_remaining_in_allowance=5,
                    preapproved_extra_calls=5,
                    calls_needed=1,
                )
                self.assertEqual((d.category, d.action), ("owner_required", None))

    def test_targeted_green_first_failure_classified_for_retry(self):
        stop = sd.Stop(
            "BLOCKED", "GREEN_VERIFICATION",
            "TARGETED-GREEN reported 1 failures and 0 errors in the approved RED selection on the candidate.",
        )
        d = sd.continuation_decision(stop, preapproved_extra_calls=2, calls_needed=2)
        self.assertEqual((d.category, d.action),
                         ("preapproved_budget", "correct_targeted_green_with_preapproved_calls"))
        d_env = sd.continuation_decision(
            sd.Stop("BLOCKED", "GREEN_VERIFICATION",
                    "Build environment or dependency resolution is blocked at TARGETED-GREEN.",
                    event_code="environment_failure"),
            preapproved_extra_calls=5, calls_needed=2,
        )
        self.assertEqual((d_env.category, d_env.action), ("owner_required", None))


class AutoSelfRepairIntegrationTest(autorun.AutoRun):
    def cancel_review(self, *, invalidate_sibling=False):
        self.providers.detail.update(risk="normal", pipeline="standard")
        original = self.providers.invoke

        def interrupted(role, *args):
            result = original(role, *args)
            if role == "tester":
                raise ProcessFailure("cancelled", "fake")
            if role == "architect" and invalidate_sibling:
                return replace(result, data={**result.data, "report": None})
            return result

        self.providers.invoke = interrupted

    def test_parallel_cancelled_review_never_disappears(self):
        self.cancel_review()
        code, output = self.auto(*autorun.NEW)
        self.assertNotEqual(code, 0, output)
        self.assertNotIn("tests", self.stages())
        self.assertNotIn("plan", self.state()["approvals"])
        self.assertIn("cancelled", output)
        before = self.stages()
        for flags in (("--auto",), ()):
            with self.subTest(flags=flags):
                code, output = self.auto("resume", "F001", *flags)
                self.assertNotEqual(code, 0, output)
                self.assertIn("unknown outcome", output)
                self.assertEqual(self.stages(), before)
                self.assertFalse(self.state().get("clarified_unfinished"))

    def test_cancelled_review_prevents_repair_of_sibling(self):
        self.cancel_review(invalidate_sibling=True)
        code, output = self.auto(*autorun.NEW)
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.stages().count("review"), 2)
        self.assertFalse(self.state().get("auto_continuations"))

    def test_provider_model_mismatch_never_buys_a_retry(self):
        original = self.providers.invoke

        def wrong_model(role, *args):
            result = original(role, *args)
            return replace(result, model="other-model") if role == "code_reviewer" else result

        self.providers.invoke = wrong_model
        code, output = self.auto(*autorun.NEW)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(self.stages().count("final-review"), 1)
        self.assertFalse(self.state().get("auto_continuations"))

    def check_no_spare_attempts(self, role, stage):
        cfg = self.root / ".verrun/verrun.toml"
        cfg.write_text(cfg.read_text().replace("max_correction_iterations = 2", "max_correction_iterations = 0"))
        self.assertEqual(load_config(cfg)["verrun"]["max_correction_iterations"], 0)
        original = self.providers.invoke

        def always_empty(requested, *args):
            result = original(requested, *args)
            return replace(result, data={**result.data, "changes": []}) if requested == role else result

        self.providers.invoke = always_empty
        code, output = self.auto(*autorun.NEW)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(self.stages().count(stage), 1)
        self.assertFalse(self.state().get("auto_continuations"))

    def test_empty_implementation_cannot_bypass_zero_correction_limit(self):
        self.check_no_spare_attempts("developer", "implement")

    def test_empty_test_proposal_cannot_bypass_zero_correction_limit(self):
        self.check_no_spare_attempts("test_writer", "tests")

    def test_invalid_completed_planner_answer_retries_once_and_stops_on_second(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        original = self.providers.invoke
        plans = []

        def flaky_plan(role, model, prompt, cwd, schema):
            res = original(role, model, prompt, cwd, schema)
            if role == "planner":
                plans.append(1)
                if len(plans) == 1:
                    data = dict(res.data)
                    data.pop("report", None)
                    return replace(res, data=data)
            return res

        self.providers.invoke = flaky_plan
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(len(plans), 2)
        self.assertEqual(self.stages().count("plan"), 2)

    def test_invalid_completed_planner_answer_stops_on_second_failure(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        original = self.providers.invoke
        plans = []

        def always_bad(role, model, prompt, cwd, schema):
            res = original(role, model, prompt, cwd, schema)
            if role == "planner":
                plans.append(1)
                data = dict(res.data)
                data.pop("report", None)
                return replace(res, data=data)
            return res

        self.providers.invoke = always_bad
        code, output = self.auto(*autorun.NEW)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(len(plans), 2)
        self.assertEqual(self.state()["events"][-1].get("code"), "invalid_model_answer")

    def test_invalid_completed_reviewer_answer_retries_once(self):
        self.providers.detail.update(risk="low", pipeline="fast")
        original = self.providers.invoke
        reviews = []

        def flaky_review(role, model, prompt, cwd, schema):
            res = original(role, model, prompt, cwd, schema)
            if role == "code_reviewer":
                reviews.append(1)
                if len(reviews) == 1:
                    data = dict(res.data)
                    data.pop("report", None)
                    return replace(res, data=data)
            return res

        self.providers.invoke = flaky_review
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(len(reviews), 2)
        self.assertEqual(self.stages().count("final-review"), 2)

    def test_writer_no_changes_in_tests_retries_once_and_completes(self):
        original = self.providers.invoke
        calls = []

        def flaky_tests(role, model, prompt, cwd, schema):
            res = original(role, model, prompt, cwd, schema)
            if role == "test_writer":
                calls.append(1)
                if len(calls) == 1:
                    return replace(res, data={**res.data, "changes": []})
            return res

        self.providers.invoke = flaky_tests
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.stages().count("tests"), 2)

    def test_writer_no_changes_in_implement_retries_once_and_stops_on_second(self):
        original = self.providers.invoke
        calls = []

        def always_empty_impl(role, model, prompt, cwd, schema):
            res = original(role, model, prompt, cwd, schema)
            if role == "developer":
                calls.append(1)
                return replace(res, data={**res.data, "changes": []})
            return res

        self.providers.invoke = always_empty_impl
        code, output = self.auto(*autorun.NEW)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.state()["events"][-1].get("code"), "writer_no_changes")

    def empty_then_refused(self, refusal, *, started=False, empty=1):
        """The developer's first `empty` answers change nothing, and the retry of the first one meets `refusal`:
        in the started call, or at the sign-in and quota check before it."""
        original, calls, refused = self.providers.invoke, [], []

        def refuse():
            if calls and not refused:
                refused.append(refusal)
                raise refusal

        def developer(role, *args):
            if role != "developer":
                return original(role, *args)
            if started:
                refuse()
            result = original(role, *args)
            calls.append(role)
            return replace(result, data={**result.data, "changes": []}) if len(calls) <= empty else result

        self.providers.invoke = developer
        if not started:
            self.providers.ready = lambda model, cwd: refuse()
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, len(calls), len(refused)), (app.STOPPED, 1, 1), output)
        self.assertEqual(self.state()["resume_stage"], "IMPLEMENTATION")
        return calls

    def test_a_retry_refused_without_an_answer_is_still_there_after_a_resume(self):
        for refusal, started in ((SignInRequired("codex"), False), (ProcessFailure("quota", "codex"), False),
                                 (ProcessFailure("quota", "codex"), True)):
            with self.subTest(refusal=str(refusal), started=started):
                self.doCleanups()
                self.setUp()
                calls = self.empty_then_refused(refusal, started=started)
                self.assertFalse(self.state()["auto_continuations"], "nothing was answered, so nothing is spent")
                code, output = self.auto("resume", "F001", "--auto")
                self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
                self.assertEqual(len(calls), 2, "the saved empty answer is read again and asked about once")

    def test_a_retry_given_back_is_still_the_only_one(self):
        calls = self.empty_then_refused(SignInRequired("codex"), empty=9)
        for expected in (2, 2):
            code, output = self.auto("resume", "F001", "--auto")
            self.assertEqual((code, len(calls)), (app.STOPPED, expected), output)
            self.assertEqual(self.state()["events"][-1].get("code"), "writer_no_changes")

    def interrupted_with_a_saved_retry(self, stage="implement"):
        """The developer's first answer at `stage` changes nothing. The one retry is saved, and the run is interrupted
        before the first of its changes is made."""
        original, apply, calls, stops = self.providers.invoke, Workflow.apply, [], []

        def developer(role, model, prompt, *args):
            result = original(role, model, prompt, *args)
            if role != "developer" or prompt.split(" · ", 2)[1] != stage:
                return result
            calls.append(prompt)
            return replace(result, data={**result.data, "changes": []}) if len(calls) == 1 else result

        def interrupted(flow, result, *, tests):
            if not tests and len(calls) == 2 and not stops:
                stops.append(result)
                raise KeyboardInterrupt
            return apply(flow, result, tests=tests)

        self.providers.invoke = developer
        with patch.object(Workflow, "apply", interrupted):
            code, output = self.auto(*autorun.NEW)
        self.assertEqual((self.state()["stage"], self.state()["resume_stage"], len(calls), len(stops)),
                         ("PAUSED", "IMPLEMENTATION", 2, 1), output)
        self.assertTrue(self.state()["auto_continuations"], "the one retry is used")
        return calls

    def test_the_saved_answer_to_the_one_retry_is_used_after_an_interruption(self):
        for flags in (("--auto",), ()):
            with self.subTest(flags=flags):
                self.doCleanups()
                self.setUp()
                calls = self.interrupted_with_a_saved_retry()
                started = self.state()["model_calls"]["started"]["implement"]
                self.auto("resume", "F001", *flags)
                self.assertEqual((self.state()["model_calls"]["started"]["implement"], len(calls)), (started, 2),
                                 "no call is started or charged for a saved answer")
                self.assertEqual(self.flow().data["edits"][legacy.PROD_PATH], "implemented\n")
                self.assertIn("implement", self.state()["reused"])

    def test_the_saved_answer_of_a_writer_that_named_no_failing_test_is_used_too(self):
        self.providers.detail.update(verification="green", risk="normal", pipeline="standard")
        passing, builds = self.gates.green, []

        def green(*args):
            builds.append(1)
            return [{"gate": "GREEN", "passed": False, "exit_code": 1, "tests": 3, "failures": 1, "errors": 0,
                     "failure_details": [{"suite": "T", "test": "encoded", "type": "AssertionError",
                                          "message": "expected a"}]}] if len(builds) == 1 else passing(*args)

        self.gates.green = green
        calls = self.interrupted_with_a_saved_retry("correct")
        self.assertIn("names none of the failing tests", calls[1])
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"], len(calls)), (0, "COMPLETED", 2), output)

    def test_only_the_same_question_about_the_same_candidate_has_that_answer(self):
        calls, answered, seen = self.interrupted_with_a_saved_retry(), Workflow.answered, []

        def watched(flow, stage, role, allowed, context):
            def found(allowed=allowed, context=context, **changed):
                with patch.dict(flow.data, changed):
                    return answered(flow, stage, role, allowed, context)

            edits = {path: text + "\n" for path, text in flow.data["edits"].items()}
            seen.append((found(), found(context={**context, "Another note": "x"}), found(allowed=[*allowed, "b.kt"]),
                         found(edits=edits), found(baseline={**flow.data["baseline"], "fingerprint": "0" * 64})))
            return False  # as for any other question: nothing is saved for it

        with patch.object(Workflow, "answered", watched):
            code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual(seen, [(True, False, False, False, False)])
        self.assertEqual((code, self.state()["events"][-1].get("code"), len(calls)),
                         (app.STOPPED, "writer_no_changes", 2), "without a saved answer the retry stays used: " + output)

    def test_a_task_without_saved_answers_has_none_to_compare(self):
        # Regression: the whole question was worked out first, which failed where no answer had ever been saved.
        self.interrupted_with_a_saved_retry()
        flow = self.flow()
        saved = flow.state.directory / "deliverables"
        question = ("implement", "developer", flow.task["implementation_files"], {})
        self.assertTrue(list(saved.glob("*.json")))
        with patch.object(Workflow, "binding", side_effect=KeyError("commit")):
            with self.assertRaises(KeyError):
                flow.answered(*question)  # a saved answer is only used after the full comparison
            shutil.rmtree(saved)
            self.assertFalse(flow.answered(*question))

    def test_a_fresh_answer_never_borrows_the_saved_retry(self):
        calls = self.interrupted_with_a_saved_retry()
        original = self.providers.invoke

        def still_empty(role, *args):
            result = original(role, *args)
            return replace(result, data={**result.data, "changes": []}) if role == "developer" else result

        self.providers.invoke, self.providers.retry_agent = still_empty, True
        code, output = self.auto("resume", "F001", "--auto", "--retry-agent")
        self.assertEqual((code, self.state()["events"][-1].get("code"), len(calls)),
                         (app.STOPPED, "writer_no_changes", 3), output)

    def test_extra_refinement_validation_refusal_retries_once_in_auto(self):
        original = self.providers.invoke
        refines = []

        def bad_refusal_once(role, model, prompt, cwd, schema):
            res = original(role, model, prompt, cwd, schema)
            if role == "refiner":
                refines.append(1)
                if len(refines) == 1:
                    data = dict(res.data)
                    data["refinement"] = {**data["refinement"], "paths": ["../escape.py"]}
                    return replace(res, data=data)
            return res

        self.providers.invoke = bad_refusal_once
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(len(refines), 2)
        retry = self.providers.inputs[1]
        self.assertIn("fix this validation error", retry)
        self.assertNotIn("only the title changes", retry)

    def test_oversized_scope_and_generic_refiner_block_never_retry_in_auto(self):
        from verrun.intake import OversizedScope
        from verrun.scope_advice import OVER_LIMIT
        from verrun.workflow_steps.refinement_retry import refusal

        self.assertIsNone(refusal(OversizedScope(f"{OVER_LIMIT}. too many files"), automatic=True))
        self.assertIsNone(refusal(Blocked("fake refiner"), automatic=True))
        self.assertIsNone(refusal(Blocked("a title is required"), automatic=True))
        self.assertIsNotNone(refusal(Blocked("bad update", code="refinement_scope"), automatic=True))
        self.assertIsNotNone(refusal(Blocked("Invalid context input: ../escape.py"), automatic=True))

    def test_missing_evidence_for_new_tests_routes_to_test_writer_once(self):
        original_green = self.gates.green
        attempts = []

        def missing_once(task, workspace, evidence, before, edited):
            attempts.append(1)
            if len(attempts) == 1:
                raise Blocked(
                    "MISSING_EVIDENCE: GREEN did not confirm a new test method in shop-dsl/src/test/kotlin/T.kt: T.testNew",
                    code="missing_evidence",
                )
            return original_green(task, workspace, evidence, before, edited)

        self.gates.green = missing_once
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages().count("tests"), 2)
        self.assertEqual(len(attempts), 2)

    def missing_file_build(self, *, always):
        passing, attempts = self.gates.green, []

        def green(*args):
            attempts.append(1)
            if always or len(attempts) == 1:
                # Exercise the runner's actual diagnostic and the retry policy together.
                paths = ["src/a.test.ts"]
                new_test_methods({"test_files": paths}, {}, {}, each=paths)
            return passing(*args)

        self.gates.green = green
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((self.stages().count("tests"), len(attempts)), (2, 2), output)
        return code, output

    def test_unreported_file_returns_to_test_writer_once(self):
        code, output = self.missing_file_build(always=False)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)

    def test_repeatedly_unreported_file_stops_for_owner(self):
        code, output = self.missing_file_build(always=True)
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("no new test ran from src/a.test.ts", output)

    def test_missing_evidence_for_mandatory_integration_gate_never_retries(self):
        original_green = self.gates.green
        attempts = []

        def missing_integration(task, workspace, evidence, before, edited):
            attempts.append(1)
            return [{
                "gate": "INTEGRATION-EVIDENCE",
                "passed": False,
                "integration_status": "MISSING_EVIDENCE",
                "reason": "integration report missing",
                "evidence": "green-evidence",
            }]

        self.gates.green = missing_integration
        code, output = self.auto(*autorun.NEW)
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.stages().count("tests"), 1)
        self.assertEqual(self.state()["events"][-1].get("code"), "missing_evidence")


if __name__ == "__main__":
    unittest.main()
