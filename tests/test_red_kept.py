"""A test accepted in RED is never lost in a later correction of the tests.

The comparison is checked on plain values. The rest is the workflow with fake agents and fake build checks: a review asks
for better tests, and the test writer gives back fewer than the accepted RED held. No model, network or provider CLI.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as legacy
from test_mixed_findings import PRODUCTION, TEST_ONLY, MixedFixture, mixed
from verrun.workflow_steps.red_feedback import lost_tests


def red(name, module="shop", owner="com.example.OrderTest", suite=None):
    return {"module": module, "suite": suite or owner, "class": owner, "name": name}


REFUSED, KEPT = red("refusesAnEmptyOrder"), red("keepsNoRefusedOrder")


class LostTests(unittest.TestCase):
    def test_the_same_tests_and_more_lose_nothing(self):
        for now in ([REFUSED, KEPT], [KEPT, REFUSED], [REFUSED, KEPT, red("namesTheReason")]):
            self.assertEqual(lost_tests([REFUSED, KEPT], now), [])
        self.assertEqual(lost_tests([], [REFUSED]), [], "the first RED has nothing to be held to")

    def test_a_test_that_is_gone_renamed_or_elsewhere_is_named(self):
        for now in ([REFUSED], [REFUSED, red("keepsNoRefusedOrders")], [REFUSED, red(KEPT["name"], module="billing")],
                    [REFUSED, red(KEPT["name"], owner="com.example.OtherTest")],
                    [REFUSED, red(KEPT["name"], suite="another suite")]):
            with self.subTest(now=now):
                self.assertEqual(lost_tests([REFUSED, KEPT], now),
                                 ["shop com.example.OrderTest.keepsNoRefusedOrder"])

    def test_a_parameterised_test_may_get_other_arguments_but_not_fewer_cases(self):
        for before, other in (("refuses(int)[1]", "refuses(int)[2]"), ("[1] total = 0", "[2] total = -1")):
            with self.subTest(before=before):
                accepted = [red(before), red(other)]
                changed = [red(before), red(other.replace("-1", "-5"))]
                self.assertEqual(lost_tests(accepted, changed), [])
                self.assertEqual(len(lost_tests(accepted, [red(before)])), 1, "one failing case fewer is a loss")


class ReviewAsksForBetterTests(MixedFixture):
    """The review is about the tests, or about both. Each RED lists the tests that failed before the fix."""

    def begin(self, *findings, reds):
        flow = self.start(mixed(*findings), green=False)
        original, self.red_runs = self.gates.red, 0

        def with_names(task, workspace, evidence):
            records = original(task, workspace, evidence)
            records[-1]["red_tests"] = [dict(item) for item in reds[min(self.red_runs, len(reds) - 1)]]
            self.red_runs += 1
            return records

        self.gates.red = with_names
        return flow

    def test_the_test_writer_puts_a_lost_test_back_before_green(self):
        flow = self.begin(TEST_ONLY, reds=([REFUSED, KEPT], [REFUSED], [REFUSED, KEPT]))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "tests", "final-review"])
        self.assertEqual(self.gates.calls, ["red", "green", "red", "red", "green"], "no GREEN without the lost test")
        self.assertEqual(flow.data["red_tests"], [REFUSED, KEPT])
        again = self.prompts("tests")[-1]
        self.assertIn("shop com.example.OrderTest.keepsNoRefusedOrder", again, "the writer is told which test is missing")
        self.assertNotIn("refusesAnEmptyOrder", again)
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n", "the production is what it was")

    def test_the_developer_is_not_called_while_a_test_is_missing(self):
        flow = self.begin(TEST_ONLY, PRODUCTION, reds=([REFUSED, KEPT], [REFUSED], [REFUSED, KEPT]))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "tests", "correct", "final-review"])
        self.assertEqual(self.at_correct[0]["gates"], ["red", "green", "red", "red"])

    def test_a_test_that_stays_away_never_gives_green(self):
        flow = self.begin(TEST_ONLY, reds=([REFUSED, KEPT], [REFUSED]))
        _, error = self.drive(flow)
        self.assertIsNotNone(error, "the task stops")
        self.assertEqual(error.code, "red_limit")
        self.assertIn("keepsNoRefusedOrder", str(error))
        self.assertEqual(self.gates.calls.count("green"), 1, "only the GREEN before the review ran")
        self.assertNotIn("verified_candidate", flow.data)
        self.assertEqual(flow.data["red_tests"], [REFUSED, KEPT], "the accepted RED is kept as it was")
        self.assertIn("set_aside", flow.data, "the production changes wait unchanged")

    def test_an_interruption_does_not_forget_the_accepted_red(self):
        flow = self.waiting(self.begin(TEST_ONLY, reds=([REFUSED, KEPT], [REFUSED], [REFUSED, KEPT])))
        resumed = self.base.flow("F001")
        self.assertEqual(resumed.data["red_tests"], flow.data["red_tests"])
        _, error = self.drive(resumed)
        self.finished(resumed, error)
        self.assertEqual(self.after_first_review(), ["tests", "tests", "final-review"])


if __name__ == "__main__":
    unittest.main()
