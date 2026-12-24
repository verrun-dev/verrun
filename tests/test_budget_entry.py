"""Auto.extend_budget: the owner at the terminal types a new total call limit for a live batch.

A first total that is a valid number above the current limit, yet below what the round needs, gets exactly one
more question. Every other insufficient answer pauses as before. No limit changes until a sufficient total has
passed the check of the binding and the call count. The terminal and the workflow are fakes.
"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main as app
from verrun.core import Blocked

CURRENT = 12   # the limit the command runs with
MADE = 10      # calls already made
RESERVED = 2   # approved calls that have not started
EXTRA = 3      # the batch that needs funding
REQUIRED = MADE + RESERVED + EXTRA  # 15


class FakeFlow:
    """The parts of a workflow extend_budget reads and writes."""

    def __init__(self):
        self.task = {"id": "T-1"}
        self.data = {}
        self.call_limit = CURRENT
        self.made = MADE
        self.identity = {"candidate": "a"}
        self.prepared = []
        self.noted = 0
        self.on_prepare = None

    def calls_made(self):
        return self.made

    def planned_calls(self):
        return ["reserved"] * RESERVED

    def binding(self, diff=False):
        return dict(self.identity)

    def prepare(self, write=True):
        self.prepared.append(write)
        if self.on_prepare:
            self.on_prepare()

    def note_limit(self):
        self.noted += 1


class BudgetEntry(unittest.TestCase):
    def setUp(self):
        self.flow = FakeFlow()
        self.auto = app.Auto(typed="verrun run-all --auto", limit=CURRENT, person=True)

    def ask(self, answers, terminal=True):
        """The result of extend_budget and the questions asked, with these answers typed in order.
        An exception among the answers is raised by the terminal instead."""
        with patch.object(app, "at_terminal", return_value=terminal), \
                patch.object(app, "terminal_answer", side_effect=list(answers)) as typed:
            try:
                return self.auto.extend_budget(self.flow, EXTRA), typed
            finally:
                self.questions = [call.args[0] for call in typed.call_args_list]

    def assert_unchanged(self):
        self.assertEqual(self.auto.limit, CURRENT)
        self.assertEqual(self.flow.call_limit, CURRENT)
        self.assertEqual(self.flow.noted, 0)

    def assert_funded(self, total):
        self.assertEqual(self.auto.limit, total)
        self.assertEqual(self.flow.call_limit, total)
        self.assertEqual(self.flow.noted, 1)
        self.assertNotIn(True, self.flow.prepared)  # the recheck never writes

    def test_sufficient_first_answer_is_stored_after_one_question(self):
        for answer, total in (("15", 15), ("99\n", 99), ("000000015", 15)):
            with self.subTest(answer=answer):
                self.setUp()
                result, typed = self.ask([answer])
                self.assertIs(result, True)
                self.assertEqual(typed.call_count, 1)
                self.assert_funded(total)

    def test_raised_but_insufficient_first_answer_gets_one_more_question(self):
        for second, total in (("15", 15), (" 20\n", 20)):
            with self.subTest(second=second):
                self.setUp()
                result, typed = self.ask(["14\n", second])
                self.assertIs(result, True)
                self.assertEqual(typed.call_count, 2)
                self.assertIn(str(REQUIRED), self.questions[1])
                self.assert_funded(total)

    def test_lowest_raise_and_highest_shortfall_both_get_the_second_question(self):
        for first in (str(CURRENT + 1), str(REQUIRED - 1), "000000014"):
            with self.subTest(first=first):
                self.setUp()
                result, typed = self.ask([first, str(REQUIRED)])
                self.assertIs(result, True)
                self.assertEqual(typed.call_count, 2)
                self.assert_funded(REQUIRED)

    def test_nothing_changes_between_the_two_questions(self):
        seen = []

        def answers(question):
            seen.append((self.auto.limit, self.flow.call_limit, self.flow.noted))
            return "14" if len(seen) == 1 else "15"

        with patch.object(app, "at_terminal", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=answers):
            self.assertIs(self.auto.extend_budget(self.flow, EXTRA), True)
        self.assertEqual(seen, [(CURRENT, CURRENT, 0)] * 2)

    def test_second_answer_gets_no_third_question(self):
        for second in ("14", "13", "", "\n", "n", "y", "abc", "12", "11", "١٥", "1500000000"):
            with self.subTest(second=second):
                self.setUp()
                result, typed = self.ask(["14", second, "15"])
                self.assertIs(result, False)
                self.assertEqual(typed.call_count, 2)
                self.assert_unchanged()

    def test_terminal_lost_at_the_second_question_pauses(self):
        result, typed = self.ask(["14", Blocked("Approval requires a human terminal")])
        self.assertIs(result, False)
        self.assertEqual(typed.call_count, 2)
        self.assert_unchanged()

    def test_other_first_answers_get_no_second_question(self):
        cases = {
            "Enter": "\n",
            "empty": "",
            "no": "n",
            "yes is not a number": "y",
            "words": "abc",
            "unchanged limit": str(CURRENT),
            "lower limit": str(CURRENT - 1),
            "zero": "0",
            "negative": "-14",
            "signed": "+14",
            "fraction": "14.0",
            "inner space": "1 4",
            "non-ASCII digits": "١٤",
            "superscript": "¹⁴",
            "ten digits": "0000000014",
            "ten digits, large": "1000000000",
        }
        for name, first in cases.items():
            with self.subTest(name):
                self.setUp()
                result, typed = self.ask([first, "15"])
                self.assertIs(result, False)
                self.assertEqual(typed.call_count, 1)
                self.assert_unchanged()

    def test_terminal_lost_at_the_first_question_pauses(self):
        result, typed = self.ask([Blocked("Approval requires a human terminal"), "15"])
        self.assertIs(result, False)
        self.assertEqual(typed.call_count, 1)
        self.assert_unchanged()

    def test_no_question_without_a_person_at_a_terminal(self):
        for person, terminal in ((False, True), (True, False), (False, False)):
            with self.subTest(person=person, terminal=terminal):
                self.setUp()
                self.auto.person = person
                result, typed = self.ask(["14", "15"], terminal=terminal)
                self.assertIs(result, False)
                self.assertEqual(typed.call_count, 0)
                self.assert_unchanged()

    def test_changed_binding_before_storing_is_refused(self):
        for answers in (["15"], ["14", "15"]):
            with self.subTest(answers=answers):
                self.setUp()
                self.flow.on_prepare = lambda: self.flow.identity.update(candidate="b")
                with self.assertRaises(Blocked):
                    self.ask(answers)
                self.assertEqual(len(self.questions), len(answers))
                self.assert_unchanged()

    def test_changed_call_count_before_storing_is_refused(self):
        for answers in (["15"], ["14", "15"], ["14", "99"]):
            with self.subTest(answers=answers):
                self.setUp()

                def one_more():
                    self.flow.made += 1

                self.flow.on_prepare = one_more
                with self.assertRaises(Blocked):
                    self.ask(answers)
                self.assertEqual(len(self.questions), len(answers))
                self.assert_unchanged()

    def test_change_while_the_second_question_is_open_is_refused(self):
        def answers(question):
            if "first" in told:
                self.flow.identity["candidate"] = "b"
                return "15"
            told.add("first")
            return "14"

        told = set()
        with patch.object(app, "at_terminal", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=answers) as typed:
            with self.assertRaises(Blocked):
                self.auto.extend_budget(self.flow, EXTRA)
        self.assertEqual(typed.call_count, 2)
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
