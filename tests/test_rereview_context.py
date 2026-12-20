"""F062: a plan rereview gets the plan before the latest revision and its own blocking findings of the round before.

The workflow runs with the scripted fake providers of test_plan_review_notes (test_verrun's fake providers and
gates): no model, network or CLI is used. Every plan, report and finding is synthetic.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_plan_review_notes
import test_review_notes
from verrun.core import Blocked
from verrun.providers import ProcessFailure
from verrun.workflow import Workflow

MARK = "[F062 regression]"
KEY = "rereview_earlier"
INSTRUCTION = "Rereview of your earlier findings"
EARLIER_PLAN = "Plan before the latest revision"
EARLIER_FINDINGS = "Your blocking findings in the round before the revision"
HEADINGS = (INSTRUCTION, EARLIER_PLAN, EARLIER_FINDINGS)
NONE = "- None: you gave no blocking findings in that round."
TESTER, ARCHITECT, SECURITY = test_plan_review_notes.TESTER, test_plan_review_notes.ARCHITECT, test_plan_review_notes.SECURITY
ROLES = ("architect", "tester")
PLAN_V1 = "# Plan\n\nPlan text PLAN-V1.\n"
PLAN_V2 = "# Plan\n\nPlan text PLAN-V2.\n"
PLAN_V3 = "# Plan\n\nPlan text PLAN-V3.\n"
REPORT = "Plan review report REVIEW-SENTINEL.\n"
CART = {"text": "Add a case for an empty cart", "severity": "blocking"}
HELPER = {"text": "Name the helper total in step 2", "severity": "blocking", "origin": "introduced"}
WORDING = {"text": "Keep the wording of step 3 short", "severity": "note"}
SESSION = {"text": "State the timeout of the session check", "severity": "blocking", "security": False}


class RereviewProviders(test_review_notes.NotesProviders):
    """Records every prompt before the call; a (stage, role) in `fail` raises its error once."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self.fail = {}

    def invoke(self, role, model, prompt, cwd, schema):
        stage = re.match(r"Task \S+ · (\S+) · ", prompt).group(1)
        self.sent.append((stage, role, prompt))
        error = self.fail.pop((stage, role), None)
        if error is not None:
            self.calls.append((stage, role, cwd))
            raise error
        return super().invoke(role, model, prompt, cwd, schema)


class RereviewFixture(test_plan_review_notes.PlanNotesFixture):
    def setUp(self):
        super().setUp()
        self.providers = RereviewProviders()

    def script(self, reviews):
        self.providers.script = {("plan", "planner"): [("DELIVERED", PLAN_V1, None)],
                                 ("consolidate", "orchestrator"): [("DELIVERED", PLAN_V2, None),
                                                                  ("DELIVERED", PLAN_V3, None)],
                                 **reviews}

    def run_plan(self, reviews, parallel=True):
        """From the specification to plan approval; returns the error the task stopped with, or None."""
        self.flow.cfg["verrun"]["parallel_reviews"] = parallel
        self.script(reviews)
        with redirect_stdout(StringIO()):
            self.flow.refine()
            self.flow.approve("baseline", self.confirm)
            try:
                self.flow.advance()
            except (Blocked, ProcessFailure) as error:
                return error
        return None

    def until_rereview(self, reviews):
        """Stops with the revised plan saved and its rereview not started; returns the plan before the revision."""
        self.flow.cfg["verrun"]["parallel_reviews"] = True
        self.script(reviews)
        with redirect_stdout(StringIO()):
            self.flow.refine()
            self.flow.approve("baseline", self.confirm)
            self.flow.advance("CHANGES_REQUIRED")
            earlier = dict(self.flow.data["plan"])
            self.flow.advance("PLAN_REVIEW")
        self.assertEqual(self.flow.data["stage"], "PLAN_REVIEW", "fixture: the revised plan waits for its rereview")
        self.assertEqual(self.flow.data.get("review_round"), "rereview", "fixture: the next round is a rereview")
        return earlier

    def resume(self, flow):
        with redirect_stdout(StringIO()):
            try:
                flow.advance()
            except (Blocked, ProcessFailure) as error:
                return error
        return None

    def sent(self, stage, role):
        return [prompt for s, r, prompt in self.providers.sent if (s, r) == (stage, role)]

    def one(self, stage, role):
        prompts = self.sent(stage, role)
        self.assertEqual(len(prompts), 1, f"fixture: one {stage} prompt for the {role}")
        return prompts[0]

    def earlier(self, prompt, what):
        """The instruction, the earlier plan and the earlier findings parts of a rereview prompt."""
        starts = []
        for heading in HEADINGS:
            self.assertIn(f"{heading}:\n", prompt, f"{MARK} {what}: the rereview prompt has the part {heading!r}")
            starts.append(prompt.find(f"{heading}:\n"))
        self.assertEqual(starts, sorted(starts), f"{MARK} {what}: instruction, earlier plan, then earlier findings")
        ends = starts[1:] + [len(prompt)]
        bodies = [prompt[start + len(heading) + 2:end].strip() for heading, start, end in zip(HEADINGS, starts, ends)]
        self.assertTrue(bodies[0], f"{MARK} {what}: the instruction part has text")
        return bodies

    def none_of_it(self, prompt, what):
        for heading in HEADINGS:
            self.assertNotIn(f"{heading}:", prompt, f"{what}: no part {heading!r}")
        self.assertNotIn(NONE, prompt, f"{what}: no line about earlier findings")

    def started(self, flow):
        return flow.data.get("model_calls", {}).get("started", {}).get("rereview", 0)


class OwnFindingsTest(RereviewFixture):
    def test_each_reviewer_gets_the_earlier_plan_and_only_its_own_blocking_findings(self):
        tails = {}
        for parallel in (True, False):
            with self.subTest(parallel_reviews=parallel):
                self.setUp()
                error = self.run_plan({TESTER: [("CHANGES_REQUIRED", REPORT, [CART, WORDING])]}, parallel)
                self.sent_back(error)
                tester, architect = self.one("rereview", "tester"), self.one("rereview", "architect")
                for prompt in (tester, architect):
                    self.assertIn("PLAN-V2", prompt, "the revised plan is still the plan under review")
                _, plan, found = self.earlier(tester, "tester")
                self.assertIn("PLAN-V1", plan, f"{MARK} the tester sees the plan before the revision")
                self.assertIn(f"- {CART['text']}", found, f"{MARK} the tester sees its blocking finding")
                self.assertNotIn(WORDING["text"], found, f"{MARK} a note is not a blocking finding")
                self.assertNotIn(NONE, found, f"{MARK} the tester had a blocking finding")
                _, plan, found = self.earlier(architect, "architect")
                self.assertIn("PLAN-V1", plan, f"{MARK} the architect sees the plan before the revision")
                self.assertIn(NONE, found, f"{MARK} the architect is told it had no blocking finding")
                self.assertNotIn(CART["text"], architect, f"{MARK} the architect never sees the tester's finding")
                tails[parallel] = {"tester": tester[tester.find(f"{INSTRUCTION}:\n"):],
                                   "architect": architect[architect.find(f"{INSTRUCTION}:\n"):]}
        self.assertEqual(tails.get(True), tails.get(False),
                         f"{MARK} parallel and sequential reviews give the same new parts")

    def test_a_rejection_without_findings_gives_the_none_line(self):
        error = self.run_plan({TESTER: [("CHANGES_REQUIRED", REPORT, None)]})
        self.sent_back(error)
        for role in ROLES:
            _, plan, found = self.earlier(self.one("rereview", role), role)
            self.assertIn("PLAN-V1", plan, f"{MARK} the {role} sees the plan before the revision")
            self.assertIn(NONE, found, f"{MARK} the {role} gave no blocking finding")

    def test_the_first_review_gets_neither_part(self):
        # Behaviour that stays: this test may pass before the change.
        error = self.run_plan({TESTER: [("CHANGES_REQUIRED", REPORT, [CART])]})
        self.sent_back(error)
        for role in ROLES:
            self.none_of_it(self.one("review", role), f"the first review by the {role}")

    def test_a_second_revision_gives_the_second_plan_and_only_round_two_findings(self):
        error = self.run_plan({TESTER: [("CHANGES_REQUIRED", REPORT, [CART])],
                               ("rereview", "architect"): [("CHANGES_REQUIRED", REPORT, [HELPER])]})
        self.ready(error)
        self.assertEqual(self.stages().count("consolidate"), 2, "fixture: the plan is revised twice")
        for role in ROLES:
            self.assertEqual(len(self.sent("rereview", role)), 2, f"fixture: the {role} reviews both revisions")
        first_tester, last_tester = self.sent("rereview", "tester")
        first_architect, last_architect = self.sent("rereview", "architect")
        _, _, found = self.earlier(first_tester, "tester, first rereview")
        self.assertIn(f"- {CART['text']}", found, f"{MARK} the first rereview holds the round-one finding")
        _, _, found = self.earlier(first_architect, "architect, first rereview")
        self.assertIn(NONE, found, f"{MARK} the architect had no round-one finding")
        _, plan, found = self.earlier(last_architect, "architect, second rereview")
        self.assertIn("PLAN-V2", plan, f"{MARK} the earlier plan is the second plan")
        self.assertIn(f"- {HELPER['text']}", found, f"{MARK} the architect sees its round-two finding")
        self.assertNotIn(NONE, found, f"{MARK} the architect had a round-two finding")
        self.assertNotIn(CART["text"], last_architect, f"{MARK} a revision replaces the findings, it does not add")
        _, plan, found = self.earlier(last_tester, "tester, second rereview")
        self.assertIn("PLAN-V2", plan, f"{MARK} the earlier plan is the second plan")
        self.assertIn(NONE, found, f"{MARK} the tester had no round-two finding")
        self.assertNotIn(CART["text"], last_tester, f"{MARK} the round-one finding is not given again")
        self.assertNotIn(HELPER["text"], last_tester, f"{MARK} the tester never sees the architect's finding")
        for prompt in (last_tester, last_architect):
            self.assertNotIn("PLAN-V1", prompt, f"{MARK} the first plan is gone after the second revision")
            self.assertIn("PLAN-V3", prompt, "the third plan is the plan under review")

    def test_three_reviewers_each_get_only_their_own_findings(self):
        with patch.object(Workflow, "security_review", return_value=True):
            error = self.run_plan({TESTER: [("CHANGES_REQUIRED", REPORT, [CART])],
                                   SECURITY: [("CHANGES_REQUIRED", REPORT, [SESSION])]})
            self.sent_back(error)
        own = {"tester": CART, "architect": None, "security_reviewer": SESSION}
        for role, finding in own.items():
            prompt = self.one("rereview", role)
            _, plan, found = self.earlier(prompt, role)
            self.assertIn("PLAN-V1", plan, f"{MARK} the {role} sees the plan before the revision")
            if finding:
                self.assertIn(f"- {finding['text']}", found, f"{MARK} the {role} sees its own finding")
            else:
                self.assertIn(NONE, found, f"{MARK} the {role} had no blocking finding")
            for other in (CART, SESSION):
                if other is not finding:
                    self.assertNotIn(other["text"], prompt, f"{MARK} the {role} never sees another's finding")


class SavedRereviewTest(RereviewFixture):
    def test_a_resumed_rereview_calls_only_the_unfinished_reviewer_with_the_same_prompt(self):
        self.providers.fail = {("rereview", "tester"): ProcessFailure("timeout", "fake")}
        error = self.run_plan({TESTER: [("CHANGES_REQUIRED", REPORT, [CART])]})
        self.assertIsInstance(error, (Blocked, ProcessFailure), "fixture: the tester's rereview fails")
        self.providers.fail = {}
        interrupted = self.one("rereview", "tester")
        architect_calls = [role for stage, role, _ in self.providers.calls if (stage, role) == ("rereview", "architect")]
        self.assertEqual(len(architect_calls), 1, "fixture: the architect finished its rereview")
        before = len(self.providers.sent)
        with redirect_stdout(StringIO()):
            self.flow.state.move("BLOCKED", "timeout")
            resumed = self.load()
            resumed.state.move(resumed.data["resume_stage"], "resume")
            resumed.advance()
        new = [(role, prompt) for stage, role, prompt in self.providers.sent[before:] if stage == "rereview"]
        self.assertEqual([role for role, _ in new], ["tester"], f"{MARK} only the unfinished reviewer is called")
        self.assertEqual(new[0][1] if new else None, interrupted, f"{MARK} the resumed call has the same prompt")
        _, plan, found = self.earlier(interrupted, "interrupted tester rereview")
        self.assertIn("PLAN-V1", plan, f"{MARK} the saved earlier plan is given")
        self.assertIn(f"- {CART['text']}", found, f"{MARK} the saved earlier finding is given")
        again = [role for stage, role, _ in self.providers.calls if (stage, role) == ("rereview", "architect")]
        self.assertEqual(len(again), 1, f"{MARK} the architect's saved answer is reused without a call")
        self.assertEqual(resumed.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the resumed rereview completes")

    def test_a_state_without_the_saved_data_is_reviewed_as_today(self):
        # Behaviour that stays: this test may pass before the change.
        self.until_rereview({TESTER: [("CHANGES_REQUIRED", REPORT, [CART])]})
        # An engine from before this change never wrote the key.
        self.flow.data.pop(KEY, None)
        self.flow.state.save()
        self.assertNotIn("rereview", self.sent_stages(), "fixture: the rereview has not started")
        old = self.load()
        binding = {**old.binding(), "stage": "rereview"}
        expected = {role: old.compact_prompt("rereview", role, binding, (), old.route_context(), report=False)
                    for role in ROLES}
        error = self.resume(old)
        self.assertIsNone(error, f"a state without the saved data does not stop: {error}")
        self.assertEqual(old.data["stage"], "PLAN_APPROVAL_REQUIRED", "the old state reaches plan approval")
        for role in ROLES:
            prompt = self.one("rereview", role)
            self.none_of_it(prompt, f"the {role} rereview of an old state")
            self.assertEqual(prompt, expected[role], f"the {role} gets today's prompt with the route only")

    def sent_stages(self):
        return [stage for stage, _, _ in self.providers.sent]

    def test_a_changed_earlier_plan_stops_the_rereview_before_any_call(self):
        earlier = self.until_rereview({TESTER: [("CHANGES_REQUIRED", REPORT, [CART])],
                                       ("rereview", "tester"): [("APPROVED", REPORT, [])]})
        self.assertNotEqual(earlier, self.flow.data["plan"], "fixture: the plan was revised")
        (self.flow.state.directory / earlier["path"]).write_text("# Plan\n\nChanged after the revision.\n")
        started = self.started(self.flow)
        stale = self.load()
        error = self.resume(stale)
        self.assertIsInstance(error, Blocked, f"{MARK} a changed earlier plan stops the task")
        self.assertIn("Stale local artifact", str(error), f"{MARK} the earlier plan is read with read_artifact")
        self.assertEqual([role for stage, role, _ in self.providers.calls if stage == "rereview"], [],
                         f"{MARK} no rereview model call is made")
        self.assertEqual(self.started(stale), started, f"{MARK} no rereview call is counted")


if __name__ == "__main__":
    unittest.main()
