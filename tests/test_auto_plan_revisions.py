"""A typed --auto covers the whole technical plan revision, with the same bounds at a terminal or away."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_auto_run import AutoRun, NEW
from verrun import main


class AutomaticPlanRevisionTest(AutoRun):
    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.needs_decision = False
        invoke = self.providers.invoke

        def review(role, model, prompt, cwd, schema):
            result = invoke(role, model, prompt, cwd, schema)
            stage = result.data["stage"]
            if role == "architect" and stage == "review":
                result.data.update(verdict="CHANGES_REQUIRED", findings=[
                    {"text": "Name the encoder.", "severity": "blocking"},
                ])
                if self.needs_decision:
                    result.data["findings"].append({"text": "Should a trailing slash be preserved?",
                                                    "origin": "decision", "severity": "blocking"})
            elif role == "architect" and stage == "rereview" and "Review round 2." in prompt:
                result.data.update(verdict="CHANGES_REQUIRED", findings=[
                    {"text": "Check the escaping example.", "origin": "missed", "severity": "blocking"},
                ])
            return result

        self.providers.invoke = review

    def check_two_rounds(self):
        # Seven calls for the original task, then two rounds of one planner and two reviewers.
        code, output = self.auto(*NEW, "--max-calls", "13")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.questions, [])
        self.assertEqual(self.state()["plan_revisions"], 2)
        self.assertEqual((self.stages().count("consolidate"), self.stages().count("rereview")), (2, 4))
        self.assertEqual(self.state()["extra_calls_by"], {"automatic": 6, "owner": 0})
        self.assertEqual(self.state()["autonomy"]["raised_call_limit"], [])
        self.assertIn("technical plan revisions and independent reviews", output)
        self.assertIn("Extra calls can run automatically within the approved scope and call limit.", output)
        self.assertNotIn("Any model call beyond these asks you first.", output)
        self.assertNotIn("You approve the plan before any code is written.", output)
        self.assertNotIn("You approve the result before the task completes.", output)

    def test_fast_summary_distinguishes_planned_calls_from_the_limit(self):
        self.providers.detail.update(risk="low", pipeline="fast")
        code, output = self.auto(*NEW, "--max-calls", "8")
        self.assertEqual(code, 0, output)
        self.assertIn("Approving also says yes to these 3 model calls", output)
        self.assertIn("Extra calls can run automatically within the approved scope and call limit.", output)
        self.assertIn("Only you can raise the limit.", output)
        self.assertNotIn("Any model call beyond these asks you first.", output)
        self.assertNotIn("This is the only approval before you approve the verified result.", output)

    def test_two_rounds_at_terminal(self):
        self.terminal = True
        self.check_two_rounds()

    def test_two_rounds_without_terminal(self):
        self.check_two_rounds()

    def test_reserved_calls_leave_only_two_for_the_second_round(self):
        code, output = self.auto(*NEW, "--max-calls", "12")
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.state()["plan_revisions"], 1)
        self.assertEqual((self.stages().count("consolidate"), self.stages().count("rereview")), (1, 2))
        self.assertEqual(self.state()["refused_batch"]["reserved"], 3)
        self.assertEqual(self.state()["refused_batch"]["calls"], 3)
        self.assertEqual(self.state()["model_calls"]["extra"], 3)

    def test_owner_decision_stops_auto_even_with_a_technical_finding(self):
        self.needs_decision = True
        code, output = self.auto(*NEW)
        self.assertEqual(code, main.STOPPED, output)
        self.assertIn("only the owner can settle", output)
        self.assertIn("Should a trailing slash be preserved?", output)
        self.assertEqual(self.state()["plan_revisions"], 0)
        self.assertNotIn("consolidate", self.stages())


class RepeatedDecisionTest(unittest.TestCase):
    def test_unresolved_owner_question_is_still_an_owner_decision_only_for_that_open_finding(self):
        from verrun.core import Blocked
        from verrun.workflow_plan import PlanRound

        flow = PlanRound()
        flow.auto = True
        flow.review_roles = lambda: ["architect", "tester"]
        flow.owner_next = lambda: "Check the request"
        question = "Should a trailing slash be preserved?"
        item = {"severity": "blocking", "text": question, "origin": "unresolved"}
        entry = {"text": question, "status": "open", "origin": "decision"}
        flow.data = {"finding_registry": {"plan": {"architect": {"entries": [entry]}}}}
        flow.stop_for_decisions({"tester": {"findings": [item]}})
        flow.stop_for_decisions({"architect": {"findings": [dict(item, text="Check encoding.")]}})
        review = {"architect": {"findings": [item]}}
        with self.assertRaisesRegex(Blocked, "only the owner can settle.*trailing slash"):
            flow.stop_for_decisions(review)
        self.assertEqual(item["origin"], "unresolved")
        entry["status"] = "closed"
        flow.stop_for_decisions(review)


if __name__ == "__main__":
    unittest.main()
