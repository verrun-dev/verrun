"""Final-review correction rounds and corrections after failed checks have separate limits.

Everything runs against a synthetic repository with fake providers and fake gates: no model, no Maven.
"""
from contextlib import redirect_stdout
from io import StringIO
import unittest

from test_resilience import GREEN_FAILURE, POINTS_AT_TEST, REVIEW, Fixture, GreenGates, legacy
from verrun.core import Blocked

MARK = "[F018 regression]"
LIMIT = "Correction limit reached; inspect the evidence"
PASS = [{"gate": "MAVEN-JAVA-21", "passed": True}]
FAIL = [GREEN_FAILURE]
PREFIXES = ("Correction ", "Review correction ", "Test correction ")
HAND_OVER = (": the implementation writer points at a test defect (redaction); "
             "the tests return to the test writer")


class CorrectionBudgetTest(Fixture):
    """Corrections after failed checks and corrections a final review asks for each have max_correction_iterations."""

    def approved(self, runs=(), final=(), *, budget=None, points_at_test=()):
        """A GREEN-only task with scripted GREEN runs and final reviews, (verdict, test changes required) per final
        review in order. The developer corrects production, unless the number of its correct call is in
        points_at_test: then it changes nothing and points at the failing test."""
        if budget is not None:
            self.base.cfg["verrun"]["max_correction_iterations"] = budget
        self.providers.detail.update(verification="green", red_suite=None)
        self.gates = self.base.gates = GreenGates(runs)
        original, final = self.providers.invoke, list(final)

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            if stage == "final-review" and final:
                data["verdict"], required = final.pop(0)
                if data["verdict"] != "APPROVED":
                    data["report"] = REVIEW
                if "test_changes_required" in data:
                    data["test_changes_required"] = required
            elif stage == "correct":
                number = self.providers.count("correct")
                if number in points_at_test:
                    data.update(report=POINTS_AT_TEST, changes=[])
                else:
                    data.update(report="Corrected the implementation.\n", changes=[
                        {"path": legacy.PROD_PATH, "before": (cwd / legacy.PROD_PATH).read_text(),
                         "after": f"implemented, correction {number}\n"}])
            elif stage == "tests" and "must be replaced" in prompt:
                change = data["changes"][0]
                change["after"] = change["after"].replace("redaction()", f"alias{self.providers.count('tests')}()")
            return result

        self.providers.invoke = invoke
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def drive(self, flow, stop=None):
        """Advance the task; the stop it ends with, or None."""
        try:
            with redirect_stdout(StringIO()):
                flow.advance(stop=stop)
        except Blocked as error:
            return error
        return None

    def notes(self, flow):
        return [event["note"] for event in flow.data["events"] if event["note"].startswith(PREFIXES)]

    def review_pot(self, flow):
        return flow.data.get("review_corrections", 0)

    def test_the_f016_sequence_reaches_final_approval(self):
        # Live regression: F016's final review asked for test changes, the next GREEN failed, and the GREEN
        # failure after it stopped the task although only one review round had been used.
        flow = self.approved([PASS, FAIL, FAIL], [("CHANGES_REQUIRED", True), ("APPROVED", False)])
        error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} GREEN failures do not use up the review round: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        self.assertEqual(flow.data["corrections"], 3, f"{MARK} corrections stays the total of both pots")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} one review correction")
        self.assertEqual(self.notes(flow), ["Test correction 1/2: final review requires test changes",
                                            "Correction 1/2", "Correction 2/2"],
                         f"{MARK} each pot counts its own corrections")
        self.assertEqual(self.gates.calls, ["green"] * 4, f"{MARK} GREEN ran after every correction")
        self.assertEqual(self.providers.count("final-review"), 2, f"{MARK} the final review ran again")

    def test_two_green_failures_leave_the_review_corrections(self):
        flow = self.approved([FAIL, FAIL], [("CHANGES_REQUIRED", False), ("APPROVED", False)])
        error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} the final review is still corrected: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        self.assertEqual(self.notes(flow), ["Correction 1/2", "Correction 2/2", "Review correction 1/2"],
                         f"{MARK} the review correction is the first of its pot")
        self.assertEqual(flow.data["corrections"], 3, f"{MARK} corrections stays the total of both pots")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} one review correction")
        self.assertEqual(self.providers.count("correct"), 3, f"{MARK} three corrections by the developer")

    def test_a_third_review_asking_for_changes_stops_the_task(self):
        flow = self.approved(final=[("CHANGES_REQUIRED", False)] * 3)
        error = self.drive(flow)
        self.assertIsInstance(error, Blocked, f"{MARK} the review pot is exhausted")
        self.assertEqual(str(error), LIMIT, f"{MARK} the stop message is unchanged")
        self.assertEqual(flow.data["corrections"], 2, f"{MARK} two corrections were made")
        self.assertEqual(self.review_pot(flow), 2, f"{MARK} both were review corrections")
        self.assertEqual(self.notes(flow), ["Review correction 1/2", "Review correction 2/2"],
                         f"{MARK} review corrections are numbered in their own pot")
        self.assertEqual(self.providers.count("final-review"), 3, f"{MARK} three final reviews")
        self.assertEqual(self.providers.count("correct"), 2, f"{MARK} no third correction")

    def test_a_third_green_failure_stops_the_task(self):
        flow = self.approved([FAIL] * 3)
        error = self.drive(flow)
        self.assertIsInstance(error, Blocked, f"{MARK} the check pot is exhausted")
        self.assertEqual(str(error), LIMIT, f"{MARK} the stop message is unchanged")
        self.assertEqual(flow.data["corrections"], 2, f"{MARK} two corrections were made")
        self.assertEqual(self.review_pot(flow), 0, f"{MARK} none of them was a review correction")
        self.assertEqual(self.notes(flow), ["Correction 1/2", "Correction 2/2"], f"{MARK} check corrections")
        self.assertEqual(self.gates.calls, ["green"] * 3, f"{MARK} GREEN ran three times")
        self.assertEqual(self.providers.count("final-review"), 0, f"{MARK} nothing unverified is reviewed")

    def test_a_limit_of_zero_stops_the_first_green_failure(self):
        flow = self.approved([FAIL], budget=0)
        error = self.drive(flow)
        self.assertIsInstance(error, Blocked, f"{MARK} no check correction is allowed")
        self.assertEqual(str(error), LIMIT, f"{MARK} the stop message is unchanged")
        self.assertEqual(flow.data["corrections"], 0, f"{MARK} no correction was made")
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} the developer is not asked")

    def test_a_limit_of_zero_stops_the_first_review_asking_for_changes(self):
        flow = self.approved(final=[("CHANGES_REQUIRED", False)], budget=0)
        error = self.drive(flow)
        self.assertIsInstance(error, Blocked, f"{MARK} no review correction is allowed")
        self.assertEqual(str(error), LIMIT, f"{MARK} the stop message is unchanged")
        self.assertEqual(flow.data["corrections"], 0, f"{MARK} no correction was made")
        self.assertEqual(self.review_pot(flow), 0, f"{MARK} no review correction was made")
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} the developer is not asked")

    def test_implementation_notes_show_each_pot_with_its_own_numbers(self):
        flow = self.approved([PASS, FAIL], [("CHANGES_REQUIRED", False), ("APPROVED", False)])
        error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} both corrections run: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        self.assertEqual(self.notes(flow), ["Review correction 1/2", "Correction 1/2"],
                         f"{MARK} the check correction after a review correction is the first of its pot")
        self.assertEqual(flow.data["corrections"], 2, f"{MARK} corrections stays the total of both pots")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} one review correction")

    def test_the_hand_over_to_the_test_writer_counts_the_check_pot(self):
        flow = self.approved([PASS, FAIL], [("CHANGES_REQUIRED", False), ("APPROVED", False)], points_at_test=(2,))
        error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} the hand-over runs: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        self.assertEqual(self.notes(flow), ["Review correction 1/2", "Correction 1/2", "Correction 1/2" + HAND_OVER],
                         f"{MARK} the hand-over line names the check correction it belongs to")
        self.assertEqual(self.providers.count("tests"), 2, f"{MARK} the test writer corrected the test")
        self.assertEqual(flow.data["corrections"], 2, f"{MARK} corrections stays the total of both pots")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} one review correction")

    def test_recheck_gives_back_a_check_correction_and_keeps_the_review_corrections(self):
        flow = self.approved([PASS, FAIL, FAIL], [("CHANGES_REQUIRED", False)])
        self.assertIsNone(self.drive(flow, "FINAL_REVIEW"), f"{MARK} GREEN passes first")
        self.assertIsNone(self.drive(flow, "IMPLEMENTATION"), f"{MARK} the final review asks for changes")
        self.assertIsNone(self.drive(flow, "GREEN_VERIFICATION"), f"{MARK} the developer corrects production")
        self.assertIsNone(self.drive(flow, "IMPLEMENTATION"), f"{MARK} GREEN fails on the correction")
        self.assertEqual(flow.data["corrections"], 2, f"{MARK} one review and one check correction")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} one review correction before the recheck")
        with redirect_stdout(StringIO()):
            flow.recheck()
        self.assertEqual(flow.data["stage"], "GREEN_VERIFICATION", f"{MARK} the checks run again")
        self.assertEqual(flow.data["corrections"], 1, f"{MARK} the recheck gives back one correction")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} the recheck leaves the review corrections")
        error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} the task goes on after the recheck: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        self.assertEqual(self.notes(flow), ["Review correction 1/2", "Correction 1/2", "Correction 1/2"],
                         f"{MARK} the check correction given back is counted again")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} still one review correction")

    def test_review_corrections_without_correction_history_count_as_zero(self):
        # A new baseline or refinement removes correction_history and resets corrections, not review_corrections.
        flow = self.approved(final=[("CHANGES_REQUIRED", False), ("APPROVED", False)])
        flow.data.pop("correction_history", None)
        flow.data["review_corrections"] = 2
        flow.data["corrections"] = 0
        flow.state.save()
        error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} the stale review pot does not stop a review correction: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")
        self.assertEqual(self.review_pot(flow), 1, f"{MARK} the review pot starts again from 0")
        self.assertEqual(flow.data["corrections"], 1, f"{MARK} one correction in total")
        self.assertEqual(self.notes(flow), ["Review correction 1/2"], f"{MARK} the first review correction")


if __name__ == "__main__":
    unittest.main()
