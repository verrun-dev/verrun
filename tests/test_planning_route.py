"""F032: the planner, the orchestrator and every plan reviewer are told how the approved task is verified.

Runs with the scripted fake providers and gates of test_review_findings: no model, network or CLI is used.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_review_findings

MARK = "[F032 regression]"
PLANNING = {"plan", "consolidate", "review", "rereview"}
OTHERS = {"refine", "tests", "implement", "final-review"}
RED = ("is RED and then GREEN", "holds the suite pkg.T", "a test of behaviour that stays may pass")
GREEN = ("is GREEN only", "An optional preview may run tests before the change", "Its result is advisory", "its absence is no finding",
         "is still a finding")


class RouteProviders(test_review_findings.ScriptedProviders):
    def __init__(self, verification):
        super().__init__()
        self.verification, self.prompts = verification, []
        self.isolated_implementation = verification == "green"

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        stage = result.data["stage"]
        self.prompts.append((stage, role, prompt))
        if stage == "refine":
            result.data["refinement"].update(verification=self.verification,
                                             red_suite="pkg.T" if self.verification == "red" else None)
        return result


class PlanningRouteTest(test_review_findings.ReviewFindingsFixture):
    def start(self, verification, parallel):
        """A task whose first plan is sent back once, so that each of the four stages runs."""
        self.setUp()
        self.providers = RouteProviders(verification)
        self.providers.script = {("review", "tester"): [("CHANGES_REQUIRED", "Name the case.\n")]}
        flow = self.flow
        flow.providers = self.providers
        flow.cfg["verrun"]["parallel_reviews"] = parallel
        return flow

    def each_route(self, check):
        for verification, own, other in (("red", RED, GREEN), ("green", GREEN, RED)):
            for parallel in (True, False):
                with self.subTest(verification=verification, parallel_reviews=parallel):
                    check(self.start(verification, parallel), own, other)

    def test_each_planning_prompt_names_the_route_of_the_task_and_no_other_prompt_does(self):
        def check(flow, own, other):
            _, error = self.final_review()
            self.assertIsNone(error, "fixture: the task reaches the final approval")
            seen = {}
            for stage, role, prompt in self.providers.prompts:
                seen.setdefault(stage, set()).add(role)
                for text in own:
                    (self.assertIn if stage in PLANNING else self.assertNotIn)(
                        text, prompt, f"{MARK} {stage} by {role}: {'' if stage in PLANNING else 'not '}told the route")
                for text in other:
                    self.assertNotIn(text, prompt, f"{MARK} {stage} by {role}: never the other route")
            self.assertLessEqual(PLANNING | OTHERS, set(seen), "fixture: each stage ran")
            for stage in ("review", "rereview"):
                self.assertEqual(seen[stage], set(flow.review_roles()), f"fixture: each reviewer ran in {stage}")
                self.assertGreater(len(seen[stage]), 1, "fixture: more than one reviewer")
        self.each_route(check)

    def test_a_resume_uses_the_saved_reviews_without_a_new_call(self):
        def check(flow, own, _):
            # Stopped after the reviews were saved and before the task noted them, as by a crash.
            _, error = self.plan_review()
            self.assertIsNone(error, "fixture: the plan is reviewed")
            prompts = {(stage, role): prompt for stage, role, prompt in self.providers.prompts}
            calls, made = len(self.providers.calls), flow.calls_made()
            for role in flow.review_roles():
                self.assertIn(own[0], prompts["rereview", role], f"{MARK} the review was told the route")
                saved = flow.saved_call("rereview", role, flow.model_for(role), {**flow.binding(), "stage": "rereview"},
                                        context=flow.route_context())
                self.assertTrue(saved[3], f"{MARK} the saved result is found with the route in the question")
            flow.data["reviews"].pop("rereview")
            counted = []
            flow.spend = lambda found, because=None: counted.extend(found)
            with redirect_stdout(StringIO()):
                reviews = flow.reviews("rereview")
            self.assertEqual({review["verdict"] for review in reviews.values()}, {"APPROVED"})
            self.assertEqual(counted, [], f"{MARK} a saved review is not counted as a call")
            self.assertEqual((len(self.providers.calls), flow.calls_made()), (calls, made), f"{MARK} and none is made")
        self.each_route(check)


if __name__ == "__main__":
    unittest.main()
