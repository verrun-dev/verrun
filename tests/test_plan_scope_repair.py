"""Plan declaration constraints and one bounded repair before independent review."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as legacy
from test_auto_run import AutoRun, NEW
from test_scope_requests import CREATE, EXTRA
from verrun import main
from verrun.provider_adapters.local import matches
from verrun.providers import SignInRequired

PLAN = [{"path": legacy.PROD_PATH, "change": "modify"}, {"path": legacy.TEST_PATH, "change": "add_tests"}]
UNKNOWN = {"path": EXTRA, "change": "create"}
REQUEST = dict(verdict="SCOPE_REQUIRED", scope_request=[CREATE], plan_files=[])


class PlanScopeRepair(AutoRun):
    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="normal", pipeline="standard")

    def respond(self, *answers, stage="plan"):
        original = self.providers.invoke
        self.plans = []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == stage:
                answer = answers[len(self.plans)]
                self.plans.append((prompt, json.loads(schema.read_text())["properties"]["plan_files"]))
                result.data.update(answer if isinstance(answer, dict) else {"plan_files": answer})
            return result

        self.providers.invoke = invoke

    def test_in_scope_repair_charges_one_call_and_keeps_both_reviews(self):
        self.respond(PLAN + [UNKNOWN], PLAN)
        code, output = self.auto(*NEW, "--max-calls", "8")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.committed())
        self.assertEqual(self.stages()[:5], ["refine", "plan", "plan", "review", "review"])
        self.assertEqual(self.state()["extra_calls_by"], {"automatic": 1, "owner": 0})
        self.assertEqual(self.state()["plan_files"]["files"], PLAN)
        self.assertEqual(self.questions, [])
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertIn("SCOPE_REQUIRED", self.plans[1][0])
        self.assertIn(EXTRA, self.plans[1][0])
        for _, schema in self.plans:
            self.assertTrue(matches([], schema))
            self.assertTrue(matches(PLAN, schema))
            self.assertFalse(matches([UNKNOWN], schema))
            self.assertFalse(matches([dict(PLAN[0], change="create")], schema))
            self.assertFalse(matches([dict(PLAN[1], change="change_tests")], schema))

    def test_extension_requires_owner_and_replans_with_new_grant(self):
        self.respond([UNKNOWN], REQUEST, PLAN + [UNKNOWN])
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages()[:6], ["refine", "plan", "plan", "plan", "review", "review"])
        question, = self.questions
        self.assertIn(EXTRA, question)
        self.assertFalse(matches([UNKNOWN], self.plans[1][1]))
        self.assertTrue(matches([UNKNOWN], self.plans[2][1]))
        self.assertIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertEqual(self.state()["extra_calls_by"]["automatic"], 2)

    def test_rejection_keeps_checkpoint_and_no_new_rights(self):
        self.respond([UNKNOWN], REQUEST)
        self.terminal, self.look = True, "n"
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (main.STOPPED, "PAUSED"), output)
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertEqual(self.state()["edits"], {})
        self.assertFalse((self.root / EXTRA).exists())
        self.assertEqual(self.stages(), ["refine", "plan", "plan"])
        self.assertIn("pending_scope", self.state())

    def test_repeated_conflict_stops_even_after_resume(self):
        self.respond([UNKNOWN], [UNKNOWN])
        code, output = self.auto(*NEW)
        self.assertEqual(code, main.STOPPED, output)
        self.assertIn("No review was started", output)
        self.assertEqual(self.auto("resume", "F001", "--auto")[0], main.STOPPED)
        self.assertEqual(self.stages(), ["refine", "plan", "plan"])

    def test_sign_in_check_does_not_spend_the_only_repair(self):
        self.respond([UNKNOWN], PLAN)

        def ready(model, cwd):
            if len(self.plans) == 1:
                raise SignInRequired(model["provider"])

        self.providers.ready = ready
        code, output = self.auto(*NEW, "--max-calls", "8")
        self.assertEqual(code, main.STOPPED, output)
        self.assertIn("Authentication required", output)
        self.assertEqual(self.stages(), ["refine", "plan"])
        self.assertNotIn("plan_scope_repair", self.state())
        self.providers.ready = None
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "8")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.committed())
        self.assertEqual(self.stages()[:5], ["refine", "plan", "plan", "review", "review"])
        self.assertEqual(self.state()["extra_calls_by"], {"automatic": 1, "owner": 0})
        self.assertIn("plan_scope_repair", self.state())

    def test_no_spare_call_leaves_original_grant_intact(self):
        self.respond([UNKNOWN])
        code, output = self.auto(*NEW, "--max-calls", "7")
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), ["refine", "plan"])
        self.assertNotIn("plan_scope_repair", self.state())
        self.assertEqual(self.state()["model_calls"]["extra"], 0)

    def test_missing_declaration_does_not_erase_the_conflict(self):
        self.respond([UNKNOWN], {})
        code, output = self.auto(*NEW)
        self.assertEqual(code, main.STOPPED, output)
        self.assertIn("must declare its files", output)
        self.assertEqual(self.stages(), ["refine", "plan", "plan"])

    def test_request_cannot_authorize_a_prohibited_file(self):
        forbidden = ".git/config"
        self.respond([dict(UNKNOWN, path=forbidden)],
                     dict(REQUEST, scope_request=[dict(CREATE, path=forbidden)]))
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, main.STOPPED, output)
        self.assertNotIn(forbidden, self.state()["refinement"]["implementation_files"])
        self.assertEqual(self.questions, [])
        self.assertNotIn("pending_scope", self.state())
        self.assertNotIn("review", self.stages())

    def test_a_revised_plan_must_also_replan_after_owner_approval(self):
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self.respond([UNKNOWN], REQUEST, PLAN + [UNKNOWN], stage="consolidate")
        self.terminal, self.look = True, "y"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages()[4:9], ["consolidate"] * 3 + ["rereview"] * 2)
        self.assertEqual(self.state()["plan_revisions"], 1)
        self.assertTrue(matches([UNKNOWN], self.plans[2][1]))
        self.assertEqual(len(self.questions), 1)

    def test_revised_plan_still_gets_both_rereviews(self):
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self.respond([dict(PLAN[1], change="change_tests")], PLAN, stage="consolidate")
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages()[4:8], ["consolidate", "consolidate", "rereview", "rereview"])
        self.assertEqual(self.state()["plan_revisions"], 1)
        self.assertEqual(self.state()["plan_files"]["files"], PLAN)


if __name__ == "__main__":
    unittest.main()
