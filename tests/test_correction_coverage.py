"""Follow a blocking finding through real workflow prompts with synthetic reviewers and gates."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_finding_edits import PROD, TEST, EditsFixture, finding
from test_mixed_findings import ROUND

RULE = "Preserve whitespace in ordinary text. Saving a tab currently replaces it with a space."
CHECK = "one related boundary case"
FIX = "fix the underlying cause"
REVIEW = "state the violated rule"


class CorrectionCoverageTest(EditsFixture):
    def test_red_round_shares_the_rule_and_rechecks_it_without_extra_calls(self):
        self.reviewed = {"code_reviewer": [[finding(RULE, [TEST, PROD])]]}
        flow = self.start(code=[("CHANGES_REQUIRED", True, None), ("APPROVED", False, None)], green=False)
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND)
        self.assertEqual(self.gates.calls, ["red", "green", "red", "green"])
        first, revised = self.prompts("tests")
        self.assertNotIn(CHECK, first)
        self.assertIn(CHECK, revised)
        self.assertIn("behavior that stays may pass", revised)
        self.assertNotIn(FIX, self.prompts("implement")[0])
        corrected, = self.prompts("correct")
        self.assertIn(FIX, corrected)
        self.assertIn("Preserve approved tests", corrected)
        review, recheck = self.prompts("final-review")
        self.assertIn(REVIEW, review)
        self.assertIn("check earlier findings", recheck)
        for prompt in (revised, corrected, recheck):
            self.assertIn(RULE, prompt)

    def test_green_test_only_finding_keeps_the_implementation_and_needs_no_red(self):
        flow = self.final_round([finding(RULE, [TEST])])
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "final-review"])
        revised = self.prompts("tests")[-1]
        self.assertIn(CHECK, revised)
        self.assertIn("no RED check", revised)
        self.assertNotIn(FIX, revised)

    def test_production_only_finding_does_not_add_a_test_writer_call(self):
        flow = self.final_round([finding(RULE, [PROD])])
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["correct", "final-review"])
        corrected, = self.prompts("correct")
        self.assertIn(FIX, corrected)
        self.assertIn(RULE, corrected)
        self.assertNotIn(CHECK, corrected)
