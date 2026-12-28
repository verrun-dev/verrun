"""A refined specification refused only for its title is asked for once more, sharing the one new attempt."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_intake
import test_refine_retry
import test_verrun as legacy
from verrun.core import Blocked, State
from verrun.intake import load_tasks, register
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import LimitReached, Workflow

MARK = "[F077 regression]"
TITLE_ERROR = "Invalid refinement title: at most 60 characters on one line"
MISSING_FIRST = test_refine_retry.FIRST
VALID = "Add a test for request timeouts in the synchronous HTTP flow"
LONG = VALID + "s"
TWO_LINES = "Fix path\nencoding"
TITLES = {"long": LONG, "valid": VALID, "two-lines": TWO_LINES, "no-title": None}
# Only the refused long-title draft carries this text, so the retry prompt can be shown to quote that draft.
DRAFT_MARKER = "F077-refused-draft-marker-q7"
DRAFT_BODY = "Relevant evidence or explicit scope."


class TitleRefiner(test_refine_retry.QueuedRefiner):
    """QueuedRefiner that can also answer with a long, a 60-character, a two-line or a missing title."""

    def __init__(self, answers):
        super().__init__(["complete" if kind in TITLES else kind for kind in answers])
        self.title_answers = [kind if kind in TITLES else None for kind in answers]

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        if self.calls[-1][0] != "refine":
            return result
        kind = self.title_answers.pop(0) if self.title_answers else None
        if kind is None:
            return result
        item = dict(result.data)
        refinement = dict(item["refinement"])
        if kind == "no-title":
            refinement.pop("title", None)
        else:
            refinement["title"] = TITLES[kind]
        item["refinement"] = refinement
        if kind == "long":
            marked = item["report"].replace(DRAFT_BODY, f"{DRAFT_BODY} {DRAFT_MARKER}", 1)
            if marked == item["report"]:
                raise AssertionError("fixture: the refused draft was not marked")
            item["report"] = marked
        return AgentResult(ProcessResult(["fake"], 0, 1.0, json.dumps(item), ""), item, model["model"], {}, "fake")


class TitleRetryTest(unittest.TestCase):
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
        self.providers = TitleRefiner(answers)
        task = self.cfg["tasks"][key]
        state = State(self.root / ".verrun/local" / key, task)
        return Workflow(self.root, self.cfg, task, state, self.providers, self.gates)

    def refine(self, flow):
        """Runs refine and returns the stop and the output, so a test ends on its assertions and not on an error."""
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                flow.refine()
            except Blocked as error:
                return error, out.getvalue()
        return None, out.getvalue()

    def refines(self):
        return sum(stage == "refine" for stage, _, _ in self.providers.calls)

    def saved_results(self, flow):
        return [json.loads(path.read_text())["result"]
                for path in sorted((flow.state.directory / "deliverables").glob("*.json"))]

    def test_a_61_character_title_then_a_60_character_title_is_refined_after_two_calls(self):
        self.assertEqual(len(LONG), 61)
        self.assertEqual(len(VALID), 60)
        flow = self.flow("long", "valid")
        error, output = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} the refiner is asked once more after a title refusal: {error}")
        self.assertIsNone(error, f"{MARK} the second answer with a 60-character title is accepted: {error}")
        self.assertEqual(flow.data["stage"], "REFINED", f"{MARK} the task is refined in the same run")
        self.assertEqual(flow.data["refinement"]["title"], VALID, f"{MARK} the 60-character title is kept whole")
        self.assertIn("specification refused, asked again", output, f"{MARK} the retry is announced")
        first, retry = self.providers.refine_prompts
        self.assertNotIn(TITLE_ERROR, first, f"{MARK} the first prompt carries no refusal")
        self.assertIn("Previous specification refused", retry, f"{MARK} the retry prompt carries the refusal")
        self.assertIn("60 characters", retry, f"{MARK} the retry prompt names the 60-character rule")
        self.assertIn("61", retry, f"{MARK} the retry prompt gives the length of the refused title")
        self.assertRegex(retry, r"(?i)period", f"{MARK} the retry prompt names the final-period rule")
        self.assertNotIn(DRAFT_MARKER, first, f"{MARK} the first prompt quotes no refused draft")
        self.assertIn(DRAFT_MARKER, retry, f"{MARK} the retry prompt includes the refused specification")
        self.assertRegex(retry, r"(?i)only (the|its) title|everything else|rest of the specification"
                                r"|keep[^\n]{0,80}(unchanged|as it is)",
                         f"{MARK} the retry prompt asks to change only the title and keep the rest")
        self.assertNotIn("refine_refusals", flow.data, f"{MARK} a recovered task records no stop")

    def test_a_long_title_twice_stops_after_two_calls_and_names_both_refusals(self):
        flow = self.flow("long", "long")
        error, _ = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} exactly two refine calls for title refusals")
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops after the second refusal")
        message = str(error)
        self.assertRegex(message, r"(?i)\btwice\b", f"{MARK} the stop says the refiner was asked twice")
        self.assertEqual(message.count(TITLE_ERROR), 2, f"{MARK} the stop names both refusals: {message}")
        self.assertEqual(flow.data.get("refine_refusals"), [TITLE_ERROR, TITLE_ERROR],
                         f"{MARK} both reasons are recorded")
        saved = State(flow.state.directory, flow.task).data
        self.assertEqual(saved.get("refine_refusals"), [TITLE_ERROR, TITLE_ERROR], f"{MARK} both reasons are saved")
        self.assertNotEqual(flow.data["stage"], "REFINED")

    def test_a_long_title_then_missing_sections_stops_after_two_calls_and_names_both(self):
        flow = self.flow("long", "joined")
        error, _ = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} title and missing sections share the one new attempt")
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops after the second refusal")
        message = str(error)
        self.assertRegex(message, r"(?i)\btwice\b", f"{MARK} the stop says the refiner was asked twice")
        self.assertIn(TITLE_ERROR, message, f"{MARK} the stop gives the title reason")
        self.assertIn(MISSING_FIRST, message, f"{MARK} the stop gives the missing-sections reason")
        self.assertLess(message.find(TITLE_ERROR), message.find(MISSING_FIRST), f"{MARK} the reasons are in order")
        self.assertEqual(flow.data.get("refine_refusals"), [TITLE_ERROR, MISSING_FIRST],
                         f"{MARK} both reasons are recorded")

    def test_missing_sections_then_a_long_title_stops_after_two_calls_and_names_both(self):
        flow = self.flow("joined", "long")
        error, _ = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} missing sections and title share the one new attempt")
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops after the second refusal")
        message = str(error)
        self.assertRegex(message, r"(?i)\btwice\b", f"{MARK} the stop says the refiner was asked twice: {message}")
        self.assertIn(MISSING_FIRST, message, f"{MARK} the stop gives the missing-sections reason")
        self.assertIn(TITLE_ERROR, message, f"{MARK} the stop gives the title reason")
        self.assertEqual(flow.data.get("refine_refusals"), [MISSING_FIRST, TITLE_ERROR],
                         f"{MARK} both reasons are recorded")

    def test_a_title_on_two_lines_is_asked_for_once_more(self):
        flow = self.flow("two-lines", "complete")
        error, output = self.refine(flow)
        self.assertEqual(self.refines(), 2, f"{MARK} a two-line title gets the one new attempt: {error}")
        self.assertIsNone(error, f"{MARK} the second answer is accepted: {error}")
        self.assertEqual(flow.data["stage"], "REFINED", f"{MARK} the task is refined in the same run")
        self.assertIn("specification refused, asked again", output, f"{MARK} the retry is announced")

    def test_the_title_retry_respects_the_call_limit(self):
        flow = self.flow("long", "valid")
        flow.call_limit = 1
        error, _ = self.refine(flow)
        self.assertIsInstance(error, LimitReached, f"{MARK} the title retry is counted against --max-calls: {error}")
        self.assertEqual(self.refines(), 1, "no call starts past the limit")
        self.assertNotIn("refine_refusals", flow.data)
        self.assertNotEqual(flow.data["stage"], "REFINED")

    def paused(self, answer="long"):
        flow = self.flow(answer)
        if answer == "empty":
            self.providers.detail["implementation_files"] = []
        flow.call_limit = 1
        error, _ = self.refine(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(flow.calls_made(), 1)
        self.assertEqual(self.saved_results(flow), [])
        flow.state.move("PAUSED", str(error))
        return flow.task["id"]

    def resumed(self, key, *answers, limit=2):
        flow = self.flow(*answers, key=key)
        flow.state.move("REFINING", "Explicit resume")
        flow.call_limit = limit
        return flow

    def test_limit_pause_keeps_the_correction_and_draft_but_never_accepts_the_refusal(self):
        key = self.paused()
        paused = self.resumed(key, limit=1)
        error, _ = self.refine(paused)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(self.refines(), 0)
        paused.state.move("PAUSED", str(error))
        resumed = self.resumed(key, "valid")
        error, _ = self.refine(resumed)
        self.assertIsNone(error)
        self.assertEqual(resumed.calls_made(), 2)
        retry, = self.providers.refine_prompts
        self.assertIn("Previous specification refused", retry)
        self.assertIn(TITLE_ERROR, retry)
        self.assertIn(DRAFT_MARKER, retry)
        self.assertEqual(resumed.data["refinement"]["title"], VALID)
        self.assertEqual([r["refinement"]["title"] for r in self.saved_results(resumed)], [VALID])

    def test_a_second_refusal_after_the_pause_exhausts_the_one_retry(self):
        key = self.paused("joined")
        resumed = self.resumed(key, "long", "valid", limit=3)
        error, _ = self.refine(resumed)
        self.assertIsInstance(error, Blocked)
        self.assertEqual(resumed.data["refine_refusals"], [MISSING_FIRST, TITLE_ERROR])
        self.assertEqual(resumed.calls_made(), 2)
        self.assertEqual(self.saved_results(resumed), [])
        resumed.state.move("BLOCKED", str(error))
        again = self.resumed(key, "valid", limit=3)
        error, _ = self.refine(again)
        self.assertIsNone(error)
        self.assertNotIn("Previous specification refused", self.providers.refine_prompts[0])

    def test_empty_scope_is_corrected_after_the_limit_pause(self):
        resumed = self.resumed(self.paused("empty"), "valid")
        error, _ = self.refine(resumed)
        self.assertIsNone(error)
        retry, = self.providers.refine_prompts
        self.assertIn("A ready specification requires concrete implementation scope", retry)
        self.assertEqual(resumed.calls_made(), 2)

    def test_first_refusal_is_out_of_the_cache_before_the_second_call_starts(self):
        flow = self.flow("long", "valid")
        invoke = self.providers.invoke

        def checked(*args, **kwargs):
            if self.refines():
                self.assertEqual(self.saved_results(flow), [])
            return invoke(*args, **kwargs)

        with patch.object(self.providers, "invoke", side_effect=checked):
            error, _ = self.refine(flow)
        self.assertIsNone(error)
        self.assertEqual(self.refines(), 2)

    def assert_fresh(self, resumed):
        error, _ = self.refine(resumed)
        self.assertIsNone(error)
        first, = self.providers.refine_prompts
        self.assertNotIn("Previous specification refused", first)
        self.assertNotIn(DRAFT_MARKER, first)

    def test_retry_agent_starts_fresh_after_the_pause(self):
        resumed = self.resumed(self.paused(), "valid")
        self.providers.retry_agent = True
        self.assert_fresh(resumed)

    def test_a_different_model_starts_fresh_after_the_pause(self):
        resumed = self.resumed(self.paused(), "valid")
        model = {**resumed.model_for("refiner"), "model": "another-refiner"}
        with patch.object(resumed, "model_for", return_value=model):
            self.assert_fresh(resumed)

    def test_a_changed_prompt_starts_fresh_after_the_pause(self):
        resumed = self.resumed(self.paused(), "valid")
        with patch.object(resumed, "refine_wording", return_value=resumed.refine_wording() + "\nNew instruction"):
            self.assert_fresh(resumed)

    def test_paused_correction_cannot_restart_a_call_with_an_unknown_outcome(self):
        resumed = self.resumed(self.paused(), "valid", limit=3)
        run = resumed.state.directory / "refine-refiner-crash"
        run.mkdir()
        (run / "result.json").write_text('{"stage":"refine", "unfinished":true}')
        error, _ = self.refine(resumed)
        self.assertIn("unknown outcome", str(error))
        self.assertEqual(self.refines(), 0)
        self.assertEqual(resumed.calls_made(), 2)
        self.assertNotIn("clarified_unfinished", resumed.data)

    def test_a_resume_after_two_title_refusals_asks_again_and_reuses_no_refused_answer(self):
        flow = self.flow("long", "long")
        self.refine(flow)
        key = flow.task["id"]
        flow.state.move("BLOCKED", "simulated stop")
        resumed = self.flow("valid", key=key)
        self.assertEqual(self.providers.refine_prompts, [])
        resumed.state.move("REFINING", "explicit resume")
        error, _ = self.refine(resumed)
        self.assertEqual(self.refines(), 1, f"{MARK} a resume makes exactly one new refine call: {error}")
        self.assertIsNone(error, f"{MARK} the new answer is accepted: {error}")
        self.assertEqual(resumed.data["stage"], "REFINED", f"{MARK} the resumed task is refined")
        self.assertNotIn(TITLE_ERROR, self.providers.refine_prompts[0], f"{MARK} the new call is a fresh attempt")
        for result in self.saved_results(resumed):
            self.assertNotEqual((result.get("refinement") or {}).get("title"), LONG,
                                f"{MARK} no refused answer is kept for reuse")

    def test_automatic_run_corrects_a_missing_title_with_the_original_draft(self):
        flow = self.flow("no-title", "valid")
        flow.auto, flow.call_limit = True, 2
        error, _ = self.refine(flow)
        self.assertIsNone(error)
        self.assertEqual(flow.calls_made(), 2)
        self.assertEqual(flow.data["refinement"]["title"], VALID)
        self.assertIn("a title is required", self.providers.refine_prompts[1])
        self.assertIn("Refused specification", self.providers.refine_prompts[1])
        self.assertEqual([r["refinement"]["title"] for r in self.saved_results(flow)], [VALID])

    def test_automatic_missing_title_shares_one_retry_and_never_raises_budget(self):
        flow = self.flow("no-title", "long", "valid")
        flow.auto, flow.call_limit = True, 3
        error, _ = self.refine(flow)
        self.assertIsInstance(error, Blocked)
        self.assertEqual(self.refines(), 2)
        self.assertIn("asked twice", str(error))
        self.assertNotIn("refinement", flow.data)

    def test_automatic_missing_title_at_limit_leaves_the_correction_pending(self):
        flow = self.flow("no-title", "valid")
        flow.auto, flow.call_limit = True, 1
        error, _ = self.refine(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(self.refines(), 1)
        self.assertNotIn("refinement", flow.data)
        self.assertEqual(self.saved_results(flow), [])

    def test_a_missing_title_still_stops_at_once(self):
        # Guards behavior that stays: this test passes before and after the change.
        flow = self.flow("no-title", "complete")
        error, _ = self.refine(flow)
        self.assertEqual(self.refines(), 1, "no second call when the title is missing")
        self.assertIsInstance(error, Blocked)
        self.assertIn("Invalid refinement title: a title is required", str(error))
        self.assertNotIn("refine_refusals", flow.data)
        self.assertEqual(flow.data["stage"], "REFINING")

    def test_an_answer_naming_a_file_outside_the_workspace_still_stops_at_once(self):
        # Guards behavior that stays: this test passes before and after the change.
        flow = self.flow("outside", "complete")
        error, _ = self.refine(flow)
        self.assertEqual(self.refines(), 1, "no second call for a refusal of another kind")
        self.assertIsInstance(error, Blocked)
        self.assertIn("Invalid context input: ../outside.py", str(error))
        self.assertNotIn("refine_refusals", flow.data)
        self.assertEqual(flow.data["stage"], "REFINING")


if __name__ == "__main__":
    unittest.main()
