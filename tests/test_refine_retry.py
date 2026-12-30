"""A refined specification refused only for missing sections is asked for once more."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_intake
import test_verrun as legacy
from verrun.core import Blocked, State
from verrun.intake import load_tasks, register
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import LimitReached, Workflow

MARK = "[refine retry]"
MISSING = "Refined specification is missing required sections ({})"
FIRST = MISSING.format("Desired behavior, Requirements")
SECOND = MISSING.format("Examples")
BODY = "\n\nRelevant evidence or explicit scope.\n"
SEPARATE = f"## Desired behavior{BODY}\n## Requirements{BODY}"
JOINED = f"## Desired behavior / Requirements{BODY}"


class QueuedRefiner(test_intake.FakeStages):
    """FakeStages whose refine answers come from a queue: complete, joined, no-examples or outside."""

    def __init__(self, answers):
        super().__init__()
        self.answers = list(answers)
        self.refine_prompts = []

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        if self.calls[-1][0] != "refine":
            return result
        self.refine_prompts.append(prompt)
        item = dict(result.data)
        kind = self.answers.pop(0) if self.answers else "complete"
        if kind == "joined":
            changed = item["report"].replace(SEPARATE, JOINED)
            if changed == item["report"]:
                raise AssertionError("fixture: the two headings were not joined")
            item["report"] = changed
        elif kind == "no-examples":
            changed = item["report"].replace("## Examples\n", "## More examples\n")
            if changed == item["report"]:
                raise AssertionError("fixture: the Examples heading was not renamed")
            item["report"] = changed
        elif kind == "wrong-list":
            item["refinement"] = {**item["refinement"], "verification": "green", "red_suite": None,
                                  "test_files": []}
        elif kind == "clarify":
            item["refinement"] = {**item["refinement"], "outcome": "needs_clarification", "verification": "green",
                                  "red_suite": None, "test_files": [], "implementation_files": []}
        elif kind == "summary":
            item["report"] = "Ready. Three files, no conflicts."
        elif kind == "outside":
            item["refinement"] = {**item["refinement"], "paths": ["../outside.py"]}
        return AgentResult(ProcessResult(["fake"], 0, 1.0, json.dumps(item), ""), item, model["model"], {}, "fake")


class RefineRetryTest(unittest.TestCase):
    def setUp(self):
        # Reuse legacy's synthetic Git fixture without inheriting its test methods.
        self.fixture = legacy.WorkflowTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.cfg = self.fixture.root, self.fixture.cfg
        self.gates = test_intake.Gates()

    def flow(self, *answers, key=None):
        if key is None:
            key, created = register(self.root, self.cfg, "Keep path encoding stable", "bug", "P1", [])
            self.assertTrue(created)
            self.cfg["tasks"] = {}
            load_tasks(self.root, self.cfg)
        self.providers = QueuedRefiner(answers)
        task = self.cfg["tasks"][key]
        state = State(self.root / ".verrun/local" / key, task)
        return Workflow(self.root, self.cfg, task, state, self.providers, self.gates)

    def refine(self, flow):
        """Runs refine and returns the stop, so a test ends on its assertions and not on an error."""
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            try:
                flow.refine()
            except Blocked as error:
                return error
        return None

    def refines(self):
        return sum(stage == "refine" for stage, _, _ in self.providers.calls)

    def saved_reports(self, flow):
        return [json.loads(path.read_text())["result"]["report"]
                for path in sorted((flow.state.directory / "deliverables").glob("*.json"))]

    def pinned_flow(self, *answers):
        flow = self.flow(*answers)
        flow.pinned_part = {"implementation_files": [legacy.PROD_PATH], "test_files": [legacy.TEST_PATH]}
        flow.auto = True
        flow.call_limit = 2
        return flow

    def test_auto_keeps_new_writers_without_asking_for_them_as_sources(self):
        flow = self.flow("complete")
        flow.auto = True
        flow.call_limit = 1
        new_test = legacy.TEST_PATH.replace("T.kt", "PriceTest.kt")
        new_source = legacy.PROD_PATH.replace("P.kt", "Price.kt")
        paths = [new_test, legacy.PROD_PATH, new_source, legacy.TEST_PATH]
        self.providers.detail.update(paths=paths, test_files=[new_test], implementation_files=[new_source],
                                     verification="green", red_suite=None)
        flow.pinned_part = {"test_files": [new_test], "implementation_files": [new_source]}
        self.assertIsNone(self.refine(flow))
        self.assertEqual(self.refines(), 1)
        self.assertEqual(flow.data["stage"], "REFINED")
        result = flow.data["refinement"]
        self.assertEqual(result["paths"], [legacy.PROD_PATH, legacy.TEST_PATH])
        self.assertEqual(result["test_files"], [new_test])
        self.assertEqual(result["implementation_files"], [new_source])
        self.assertFalse(flow.data["approvals"])
        saved, = (flow.state.directory / "deliverables").glob("*.json")
        self.assertEqual(json.loads(saved.read_text())["result"]["refinement"]["paths"], paths)

    def test_missing_reads_and_invalid_new_writers_still_block(self):
        from verrun.workflow_steps.refinement import source_context
        from verrun.intake import validate_scope

        self.flow("complete")
        new = legacy.TEST_PATH.replace("T.kt", "New.kt")
        removed = legacy.TEST_PATH.replace("T.kt", "Removed.kt")
        folder = Path(legacy.TEST_PATH).parent.as_posix()
        link = self.root / new
        outside = "private/Unsafe.kt"
        manifest = {removed: {"kind": "M"}}

        def check(read, writer):
            detail = {**self.providers.detail, "paths": [read], "test_files": [writer]}
            with self.assertRaises(Blocked):
                validate_scope(self.root, self.cfg, source_context(self.root, self.cfg, manifest, detail))

        pending = {**self.providers.detail, "paths": [new], "test_files": [new]}
        self.assertIs(source_context(self.root, self.cfg, None, pending), pending)
        unclear = {**pending, "outcome": "needs_clarification"}
        self.assertIs(source_context(self.root, self.cfg, manifest, unclear), unclear)
        check(new, legacy.TEST_PATH)
        check(removed, removed)
        check(outside, outside)
        check(folder, folder)
        check(folder + "/../escape.kt", folder + "/../escape.kt")
        check(legacy.PROD_PATH.replace("P.kt", "Bad.kt"), legacy.PROD_PATH.replace("P.kt", "Bad.kt"))
        link.symlink_to("absent")
        check(new, new)

    def test_manual_refinement_keeps_the_original_context_validation(self):
        flow = self.flow("complete")
        new = legacy.TEST_PATH.replace("T.kt", "New.kt")
        self.providers.detail.update(paths=[new], test_files=[new], verification="green", red_suite=None)
        self.assertIn("Invalid context input", str(self.refine(flow)))

    def test_pin_mismatch_uses_one_bounded_retry_before_replacing_the_specification(self):
        flow = self.pinned_flow("wrong-list", "complete")
        hint = flow.schema_for("refine", ())["properties"]["refinement"]["description"]
        self.assertIn("match the request", hint)
        self.assertIsNone(self.refine(flow))
        self.assertEqual(flow.data["stage"], "REFINED")
        self.assertEqual(self.refines(), 2)
        self.assertIn("pinned file lists", self.providers.refine_prompts[-1])
        self.assertEqual(flow.data["refinement"]["test_files"], [legacy.TEST_PATH])

    def test_pinned_deletions_need_preserve_and_cannot_be_omitted(self):
        flow = self.pinned_flow("complete", "complete")
        flow.pinned_part["delete_files"] = [legacy.PROD_PATH]
        fields = flow.schema_for("refine", ())["properties"]["refinement"]
        self.assertIn("60 characters", fields["properties"]["title"]["description"])
        hint = fields["description"]
        self.assertIn("preserve", hint)
        self.assertIn("delete_files", hint)
        original = flow.spec_path.read_bytes()
        self.assertIn("pinned file lists", str(self.refine(flow)))
        self.assertEqual(flow.spec_path.read_bytes(), original)
        self.assertEqual(self.refines(), 2)

    def test_two_bad_scopes_leave_the_pinned_request_and_approvals_untouched(self):
        flow = self.pinned_flow("wrong-list", "wrong-list")
        original = flow.spec_path.read_bytes()
        self.assertIn("pinned file lists", str(self.refine(flow)))
        self.assertEqual(self.refines(), 2)
        self.assertNotIn("pending_refinement", flow.data)
        self.assertEqual(flow.spec_path.read_bytes(), original)
        self.assertFalse(flow.data["approvals"])

    def test_pinned_clarification_never_becomes_permission_to_write(self):
        flow = self.pinned_flow("clarify")
        self.assertIsNone(self.refine(flow))
        self.assertEqual(self.refines(), 1)
        self.assertEqual(flow.data["refinement"]["outcome"], "needs_clarification")
        self.assertFalse(flow.data["approvals"])

    def test_the_report_field_requests_the_full_spec_and_a_short_summary_gets_specific_feedback(self):
        flow = self.flow("summary", "complete")
        flow.auto = True
        flow.call_limit = 2
        fields = flow.schema_for("refine", ())["properties"]
        instruction = fields["report"]["description"]
        self.assertIn(flow.task["id"], instruction)
        self.assertIn("Acceptance criteria", instruction)
        self.assertNotIn("description", flow.schema_for("implement", ())["properties"]["report"])
        self.assertIsNone(self.refine(flow))
        self.assertEqual(flow.data["stage"], "REFINED")
        first, retry = self.providers.refine_prompts
        message = f"Refined specification must include {flow.task['id']} in report"
        self.assertNotIn(message, first)
        self.assertIn(message, retry)
        self.assertNotIn("oversized", retry)
        self.assertNotIn("Three files, no conflicts.", flow.spec_path.read_text())

    def test_a_missing_requirements_section_is_asked_for_once_more_in_the_same_run(self):
        flow = self.flow("joined", "complete")
        error = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} the refiner is asked once more after a missing-sections refusal")
        self.assertIsNone(error, f"{MARK} the second, complete answer is accepted: {error}")
        self.assertEqual(flow.data["stage"], "REFINED", f"{MARK} the task is refined in the same run")
        first, retry = self.providers.refine_prompts
        self.assertNotIn(FIRST, first, f"{MARK} the first prompt carries no refusal")
        self.assertIn(FIRST, retry, f"{MARK} the retry prompt states the refusal reason")
        self.assertIn("Desired behavior, Requirements", retry, f"{MARK} the retry prompt names the missing sections")
        self.assertNotIn("refine_refusals", flow.data, f"{MARK} a recovered task records no stop")

    def test_two_missing_sections_refusals_stop_after_two_calls_and_record_both_reasons(self):
        flow = self.flow("joined", "no-examples")
        error = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} exactly two refine calls for missing sections")
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops after the second refusal")
        message = str(error)
        self.assertRegex(message, r"(?i)\btwice\b", f"{MARK} the stop says the refiner was asked twice")
        self.assertIn(FIRST, message, f"{MARK} the stop gives the first reason")
        self.assertIn(SECOND, message, f"{MARK} the stop gives the second reason")
        self.assertLess(message.find(FIRST), message.find(SECOND), f"{MARK} the reasons are given in order")
        self.assertEqual(flow.data.get("refine_refusals"), [FIRST, SECOND], f"{MARK} both reasons are recorded")
        saved = State(flow.state.directory, flow.task).data
        self.assertEqual(saved.get("refine_refusals"), [FIRST, SECOND], f"{MARK} both reasons are saved")
        self.assertNotEqual(flow.data["stage"], "REFINED")

    def test_a_resume_after_that_stop_asks_the_refiner_once_more_and_reuses_no_refused_answer(self):
        flow = self.flow("joined", "no-examples")
        self.refine(flow)
        key = flow.task["id"]
        flow.state.move("BLOCKED", "simulated stop")
        resumed = self.flow("complete", key=key)
        self.assertEqual(self.providers.refine_prompts, [])
        resumed.state.move("REFINING", "explicit resume")
        error = self.refine(resumed)
        self.assertEqual(self.refines(), 1, f"{MARK} a resume makes exactly one new refine call")
        self.assertIsNone(error, f"{MARK} the new, complete answer is accepted: {error}")
        self.assertEqual(resumed.data["stage"], "REFINED", f"{MARK} the resumed task is refined")
        self.assertNotIn(FIRST, self.providers.refine_prompts[0], f"{MARK} the new call is a fresh first attempt")
        for report in self.saved_reports(resumed):
            self.assertNotIn(JOINED, report, f"{MARK} no refused answer is kept for reuse")
            self.assertIn("## Examples\n", report, f"{MARK} no refused answer is kept for reuse")

    def test_an_answer_refused_for_a_path_outside_the_workspace_is_not_asked_for_again(self):
        # Guards behavior that stays: this test passes before and after the change.
        flow = self.flow("outside", "complete")
        error = self.refine(flow)
        self.assertEqual(self.refines(), 1, "no second call for a refusal of another kind")
        self.assertIsInstance(error, Blocked)
        self.assertIn("Invalid context input: ../outside.py", str(error))
        self.assertNotIn("missing required sections", str(error))
        self.assertNotIn("refine_refusals", flow.data)
        self.assertEqual(flow.data["stage"], "REFINING")
        self.assertEqual(len(self.saved_reports(flow)), 1, "the saved answer is kept and replayed as today")

    def test_the_second_refine_call_respects_the_call_limit(self):
        flow = self.flow("joined", "complete")
        flow.call_limit = 1
        error = self.refine(flow)
        self.assertIsInstance(error, LimitReached, f"{MARK} the retry is counted against --max-calls: {error}")
        self.assertEqual(self.refines(), 1, "no call starts past the limit")
        self.assertNotIn("refine_refusals", flow.data)
        self.assertNotEqual(flow.data["stage"], "REFINED")


if __name__ == "__main__":
    unittest.main()
