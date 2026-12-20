"""F089: a blocking final review finding whose edits name an approved test file and an approved implementation file
goes to both writers in one mixed round, test writer first, as two findings (one per file) already did.

The workflow runs with the fake agents and gates of test_finding_edits and test_mixed_findings: no model, network or
provider CLI is used. Every path and text here is synthetic, and no value is credential-shaped.
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_finding_edits import PROD, TASK, TEST, TEST_ONLY, EditsFixture, finding
from test_mixed_findings import KEY, ROUND, TEST_CORRECTION
from verrun import views
from verrun.workflow import (PENDING_IMPLEMENTATION, REFUSED_BATCH, LimitReached, implementation_findings,
                             test_writer_first)

MARK = "[F089 regression]"
SCRIPT = [("CHANGES_REQUIRED", False, None), ("APPROVED", False, None)]


def both():
    return finding(TEST_ONLY, [TEST, PROD])


class HelpersTest(unittest.TestCase):
    def test_a_finding_naming_a_test_and_an_implementation_file_sends_the_test_writer_first(self):
        self.assertTrue(test_writer_first(TASK, [both()], False),
                        f"{MARK} a test file among the edits sends the test writer too")
        self.assertEqual(implementation_findings(TASK, [both()]), [both()],
                         f"{MARK} the implementation writer still gets the finding")
        self.assertFalse(test_writer_first(TASK, [both()], False, updated=frozenset({TEST})),
                         f"{MARK} a file with an approved test update sends no test writer")
        shared = {"test_files": [TEST], "implementation_files": [PROD, TEST]}
        self.assertFalse(test_writer_first(shared, [finding(TEST_ONLY, [TEST])], False),
                         f"{MARK} a file that is also an implementation file keeps the implementation route")


class BothWritersTest(EditsFixture):
    def corrections(self):
        return [prompt for prompt in self.prompts("tests") if TEST_CORRECTION in prompt]

    def test_both_writers_correct_it_in_one_round(self):
        flow = self.final_round([both()])
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND, f"{MARK} the test writer, the implementation writer, a review")
        tests = self.corrections()
        self.assertEqual(len(tests), 1, f"{MARK} the test writer is called once for the review")
        self.assertIn(TEST_ONLY, tests[0], f"{MARK} the test writer is told the finding")
        correct = self.prompts("correct")
        self.assertEqual(len(correct), 1, f"{MARK} the implementation writer is called once")
        self.assertIn(TEST_ONLY, correct[0], f"{MARK} the implementation writer is told the finding")
        self.assertEqual(self.key_before_test_writer, [True], f"{MARK} its step is saved before the test writer runs")
        self.assertIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow), f"{MARK} the tests go back")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one review correction is counted")
        self.assertNotIn(KEY, flow.data, f"{MARK} nothing waits after the round")
        self.assertNotIn(KEY, self.saved(), f"{MARK} nothing waits in the saved state")

    def test_a_final_security_review_finding_goes_to_both_writers(self):
        flow = self.final_round([both()], role="security_reviewer", risk="security")
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND + ["final-review"],
                         f"{MARK} both writers, then the security and the code review")
        self.assertEqual(len(self.corrections()), 1, f"{MARK} the test writer corrects the security finding")
        self.assertIn(TEST_ONLY, self.prompts("correct")[0], f"{MARK} the implementation writer is told the finding")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one review correction is counted")


class RedRouteTest(EditsFixture):
    def test_the_corrected_tests_fail_again_before_the_production_changes_return(self):
        self.reviewed = {"code_reviewer": [[both()]]}
        flow = self.start(code=SCRIPT, green=False)
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND, f"{MARK} both writers run in one round")
        self.assertEqual(self.gates.calls, ["red", "green", "red", "green"], f"{MARK} RED again, then one GREEN")
        self.assertEqual(len(self.at_correct), 1, f"{MARK} the implementation writer is called once")
        self.assertEqual(self.at_correct[0]["gates"], ["red", "green", "red"], f"{MARK} RED runs before it")
        self.assertEqual(self.at_correct[0]["production"], "implemented\n",
                         f"{MARK} the production changes set aside are back before it is called")
        for key in (KEY, "set_aside", "correction_reason"):
            self.assertNotIn(key, flow.data, f"{MARK} no {key} is left")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one correction in each counter")


class CallLimitTest(EditsFixture):
    def stopped(self, risk=None):
        """An automatic run whose limit is one call short of the mixed round: the task, the error and the calls."""
        role = "security_reviewer" if risk else "code_reviewer"
        self.reviewed = {role: [[both()]]}
        flow = self.start(**{"security" if risk else "code": SCRIPT}, green=False, risk=risk)
        flow = self.at_final_review(flow)
        made, gates = flow.calls_made(), list(self.gates.calls)
        writers = (self.providers.count("tests"), self.providers.count("correct"))
        reviews = 2 if risk else 1
        first = reviews  # collect both independent reviews when the budget covers them
        flow.auto, flow.call_limit = True, made + first + reviews + 1
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached, f"{MARK} both writers and the review(s) do not fit: {error}")
        self.assertEqual(flow.calls_made(), made + first, f"{MARK} only the first review round was made")
        self.assertEqual((self.providers.count("tests"), self.providers.count("correct")), writers,
                         f"{MARK} no writer was called")
        self.assertEqual(self.gates.calls, gates, f"{MARK} no RED or GREEN ran")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} the task stays at the final review")
        self.assertEqual(self.saved()["stage"], "FINAL_REVIEW", f"{MARK} the saved task stays at the final review")
        self.assertNotIn("set_aside", flow.data, f"{MARK} no production change is set aside")
        self.assertNotIn(PENDING_IMPLEMENTATION, flow.data, f"{MARK} no implementation step waits")
        self.assertNotIn(PENDING_IMPLEMENTATION, self.saved(), f"{MARK} no implementation step is saved")
        calls = 2 + reviews
        self.assertEqual(flow.data[REFUSED_BATCH]["calls"], calls, f"{MARK} the refused round is saved whole")
        spent = views.over_limit(flow, str(error), flow.calls_made())
        self.assertIsNotNone(spent, f"{MARK} the stop is read as a limit stop: {error}")
        self.assertEqual(spent[1], calls, f"{MARK} the stop names the calls of the whole round")
        self.assertEqual(views.calls_needed(flow), calls, f"{MARK} the status counts the same round")
        flow.call_limit = made + first + calls
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(flow.calls_made(), made + first + calls, f"{MARK} the round fits the higher limit")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one review correction is counted")

    def test_nothing_starts_when_the_limit_allows_only_one_writer(self):
        self.stopped()

    def test_a_security_finding_needs_both_writers_and_both_reviews(self):
        self.stopped("security")


class ViewsTest(EditsFixture):
    def test_status_counts_both_writers_and_the_review(self):
        flow = self.at_final_review(self.start())
        review = {"verdict": "CHANGES_REQUIRED", "findings": [both()]}
        flow.data["final_review"] = review
        self.assertTrue(views.mixed_round(flow, review), f"{MARK} the status sees a mixed round")
        self.assertEqual(views.calls_needed(flow), 3, f"{MARK} two writers and the final review")


class UnchangedRoutesTest(EditsFixture):
    # Regression guards: these pass before and after the change.
    def test_an_updated_test_file_and_an_implementation_file_go_to_the_implementation_writer(self):
        flow = self.at_final_review(self.final_round([both()]))
        flow.updated_paths = lambda: frozenset({TEST})
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["correct", "final-review"],
                         f"{MARK} the updated file routes no writer")
        self.assertNotIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow), f"{MARK} the tests do not go back")

    def test_test_only_edits_go_to_the_test_writer(self):
        _, after = self.routed([finding(TEST_ONLY, [TEST])])
        self.assertEqual(after, ["tests", "final-review"], f"{MARK} only the test writer runs")

    def test_implementation_only_edits_go_to_the_implementation_writer(self):
        _, after = self.routed([finding(TEST_ONLY, [PROD])])
        self.assertEqual(after, ["correct", "final-review"], f"{MARK} only the implementation writer runs")


if __name__ == "__main__":
    unittest.main()
