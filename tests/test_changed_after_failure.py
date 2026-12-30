"""A new test that failed in GREEN before the tests were changed is named where a person decides.

GREEN proves the tests it ran, not an earlier version of them. The facts come from the saved gates and runs, so a
resumed task says the same, and nothing is added to the state. The fake agents and builds run no model and no tests.
"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import changed_tests
from verrun.cli_commands.approval_rules import Pending, refusal

LIMIT = {"suite": "test_limit", "test": "LimitTest.test_600_is_free", "type": "AssertionError",
         "message": "49 != 0 : 600 is free"}
ZERO = {"suite": "test_limit", "test": "LimitTest.test_zero_pays", "type": "AssertionError", "message": "0 != 49"}


def gate(candidate, *failed):
    return {"gate": "UNITTEST", "passed": not failed, "candidate": candidate, "failure_details": list(failed)}


def run(stage, candidate, **extra):
    return {"stage": stage, "binding": {"diff_hash": candidate}, "verdict": "DELIVERED",
            "artifact": {"path": f"{stage}-{candidate}/report.md"}, **extra}


def record(gates, runs, code="implement-tests/report.md"):
    return {"gates": gates, "runs": [run("tests", None), run("implement", "tests"), *runs],
            "writer_reports": {"implementation": {"artifact": {"path": code}}}}


def found(data):
    return changed_tests.after_failure(data, data["runs"])


class FromTheSavedRecord(unittest.TestCase):
    def names(self, data):
        return [item["test"] for item in found(data)]

    def test_control_spaces_do_not_leave_part_of_a_key_in_the_saved_failure_summary(self):
        first, last = "Zq7" * 4, "Xw9" * 5
        for split in "\v\f\x1c\x1d\x1e\x1f":
            item = {**LIMIT, "message": "key = sk-" + first + split + last}
            data = record([gate("one", item)], [run("correct", "one"), run("tests", "one")])
            with self.subTest(code=ord(split)):
                text = found(data)[0]["message"]
                self.assertTrue("[redacted]" in text and first not in text and last not in text)

    def test_a_failure_that_only_the_tests_answered_is_found_with_its_first_result(self):
        data = record([gate("one", LIMIT), gate("two")],
                      [run("correct", "one"), run("tests", "one"), run("final-review", "two")])
        before = deepcopy(data)
        self.assertEqual(found(data), [
            {"test": "LimitTest.test_600_is_free", "message": "49 != 0 : 600 is free",
             "report": "correct-one/report.md", "same_code": True}])
        self.assertEqual(data, before, "reading the record adds nothing to it")

    def test_a_failure_that_the_code_answered_is_not(self):
        data = record([gate("one", LIMIT), gate("two")], [run("correct", "one"), run("final-review", "two")],
                      "correct-one/report.md")
        self.assertEqual(found(data), [])

    def test_only_what_still_failed_when_the_tests_went_back_is_named(self):
        data = record([gate("one", LIMIT, ZERO), gate("two", ZERO), gate("three")],
                      [run("correct", "one"), run("correct", "two"), run("tests", "two")], "correct-one/report.md")
        self.assertEqual(self.names(data), ["LimitTest.test_zero_pays"])
        self.assertTrue(found(data)[0]["same_code"], "the code was corrected before this failure")

    def test_the_first_version_counts_over_two_rounds(self):
        later = {**LIMIT, "message": "49 != 0 : 620 is free"}
        data = record([gate("one", LIMIT), gate("two", later), gate("three")],
                      [run("correct", "one"), run("tests", "one"), run("correct", "two"), run("tests", "two")])
        self.assertEqual([(item["message"], item["same_code"]) for item in found(data)],
                         [("49 != 0 : 600 is free", True)])

    def test_code_that_changed_later_is_never_called_the_same(self):
        data = record([gate("one", LIMIT, ZERO), gate("two", ZERO), gate("three")],
                      [run("correct", "one"), run("tests", "one"), run("correct", "two")], "correct-two/report.md")
        self.assertEqual({item["same_code"] for item in found(data)}, {False})
        self.assertEqual({changed_tests.what_changed(item) for item in found(data)},
                         {"The tests were changed before GREEN passed"})
        del data["writer_reports"]
        self.assertEqual({item["same_code"] for item in found(data)}, {False}, "unknown")

    def test_a_call_without_an_answer_is_passed_over(self):
        stopped = {**run("correct", "one"), "failure_kind": "quota"}
        del stopped["verdict"]
        data = record([gate("one", LIMIT), gate("two")], [stopped, run("correct", "one"), stopped, run("tests", "one")])
        self.assertEqual(self.names(data), ["LimitTest.test_600_is_free"])

    def test_tests_changed_for_the_final_review_or_in_an_earlier_attempt_are_not(self):
        runs = [run("correct", "one"), run("tests", "one"), run("final-review", "two"), run("tests", "two")]
        self.assertEqual(found(record([gate("two")], runs)), [],
                         "a new baseline or an adopted commit clears the gates, and the earlier attempt with them")

    def test_the_same_candidate_in_an_attempt_before_the_scope_was_approved_again_is_not(self):
        runs = [run("correct", "one", artifact_directory="correct-1"),
                run("tests", "one", artifact_directory="tests-1"),
                run("correct", "one", artifact_directory="correct-2"), run("final-review", "two")]
        data = record([gate("one", LIMIT), gate("two")], runs)
        self.assertEqual(self.names(data), ["LimitTest.test_600_is_free"])
        self.assertEqual(self.names({**data, "prior_model_runs": ["correct-1", "tests-1"]}), [])

    def test_a_long_or_multiline_result_is_one_short_line_without_a_credential(self):
        secret = "Authorization: Bearer ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
        noisy = {**LIMIT, "message": f"Lists differ:\n\x1b[31m- 1\n{secret}\n" + "x" * 900}
        data = record([gate("one", noisy)], [run("correct", "one"), run("tests", "one")])
        message = found(data)[0]["message"]
        self.assertLessEqual(len(message), 200)
        self.assertNotRegex(message, r"[\n\x1b]|ABCDEFGHIJ")


class Rule(unittest.TestCase):
    def test_an_automatic_run_leaves_only_the_final_approval_of_such_a_candidate_to_a_person(self):
        said = refusal(Pending("final", commit_offer=True, changed_tests=("LimitTest.test_600_is_free",)))
        # The test itself may be gone or renamed by now, so nothing is said about it passing.
        self.assertIn("GREEN failed on LimitTest.test_600_is_free and passed only after the tests were changed", said)
        self.assertIsNone(refusal(Pending("final", commit_offer=True)))
        self.assertIsNone(refusal(Pending("baseline", changed_tests=("LimitTest.test_600_is_free",))))
