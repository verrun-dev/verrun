"""F070: a review that asks for changes is counted in one line that says what happens next, and on a terminal with
colour the verdict and the blocking findings are bold.

The workflow runs with the scripted fake providers of test_review_notes (test_verrun's fake providers and gates): no
model, network or CLI is used. No value here is credential-shaped.
"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import os
from pathlib import Path
import re
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_review_notes as notes
import test_verrun as legacy
from test_review_notes import BLOCKING, CLEAN, CODE, NOTE, REPORT, SECURITY
from verrun import progress
from verrun.core import Blocked
from verrun.progress import BOLD, BOLD_RED, BOLD_YELLOW, RESET, TAG
from verrun.workflow import LimitReached, Unauthorized, Workflow, findings_summary

MARK = "[F070 regression]"
SECOND = {"text": "The empty path is not handled in P.kt", "severity": "blocking"}
IN_TEST = {"text": f"{legacy.TEST_PATH}:12 asserts nothing", "severity": "blocking"}
TESTER, ARCHITECT = ("review", "tester"), ("review", "architect")
UNNEEDED = "nothing is needed from you"
SGR = re.compile(r"\x1b\[[0-9;]*m")
CONTROL = re.compile(r"\r\x1b\[K")  # the live line is cleared before every permanent line


class Terminal(StringIO):
    def isatty(self):
        return True


class Shown(notes.NotesFixture):
    """Runs the steps of a task and keeps what they print, on a pipe or on a terminal with colour."""

    def run_to(self, script, stop=None, *, risk="normal", terminal=False, before=None):
        """What the final review step prints, and the error it stopped with or None."""
        self.providers.risk, self.providers.script = risk, script
        with redirect_stdout(StringIO()):
            self.flow.refine()
            self.flow.approve("baseline", self.confirm)
            self.flow.advance()
            self.flow.approve("plan", self.confirm)
            self.flow.advance(stop="FINAL_REVIEW")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW", f"{MARK} fixture: the run reaches the final review")
        if before:
            before()
        return self.step(lambda: self.flow.advance(stop=stop), terminal)

    def plan(self, script, *, terminal=False, before=None, stop="CHANGES_REQUIRED"):
        self.providers.script = script
        with redirect_stdout(StringIO()):
            self.flow.refine()
            self.flow.approve("baseline", self.confirm)
            self.flow.advance(stop="PLAN_REVIEW")
        if before:
            before()
        return self.step(lambda: self.flow.advance(stop=stop), terminal)

    def step(self, action, terminal=False):
        output = Terminal() if terminal else StringIO()
        if terminal:
            self.addCleanup(progress.style, progress.style(True))
            clean = {name: value for name, value in os.environ.items()
                     if name not in {"NO_COLOR", "TERM", *progress.CI_VARIABLES}}
            environment = patch.dict(os.environ, clean, clear=True)
            environment.start()
            self.addCleanup(environment.stop)
        try:
            with redirect_stdout(output):
                action()
        except (Blocked, LimitReached, Unauthorized) as error:
            return CONTROL.sub("", output.getvalue()), error
        return CONTROL.sub("", output.getvalue()), None

    def summaries(self, output):
        return [line for line in SGR.sub("", output).splitlines() if re.match(r"\[VERRUN\] \d+ blocking finding", line)]

    def one_summary(self, output):
        found = self.summaries(output)
        self.assertEqual(len(found), 1, f"{MARK} exactly one line counts the findings in:\n{output}")
        return found[0]


class FinalReviewLineTest(Shown):
    def test_the_developer_route_counts_the_findings_and_says_who_corrects_them(self):
        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [NOTE, BLOCKING, SECOND]),
                                            ("APPROVED", CLEAN, [])]}, stop="IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} {error}")
        self.assertEqual(self.one_summary(output), "[VERRUN] 2 blocking findings, 1 note · the developer corrects them "
                                                   f"now · {UNNEEDED}", MARK)
        lines = output.splitlines()
        at = lines.index(self.one_summary(output))
        self.assertEqual(lines[at - 4:at], ["  Review findings:", f"  - blocking: {BLOCKING['text']}",
                                           f"  - blocking: {SECOND['text']}", f"  - note: {NOTE['text']}"],
                         f"{MARK} the line follows the findings; blocking findings come first, in today's words")
        self.assertEqual(lines[at + 1], "[VERRUN] IMPLEMENTATION · Review correction 1/2",
                         f"{MARK} it is said when the engine has decided, directly before the task moves")

    def test_one_blocking_finding_is_counted_in_the_singular(self):
        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, stop="IMPLEMENTATION")
        self.assertEqual(self.one_summary(output),
                         f"[VERRUN] 1 blocking finding · the developer corrects it now · {UNNEEDED}", MARK)

    def test_a_finding_about_the_tests_alone_goes_to_the_test_writer(self):
        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [IN_TEST], {"test_changes_required": True})]},
                                stop="TEST_IMPLEMENTATION")
        self.assertEqual(self.one_summary(output),
                         f"[VERRUN] 1 blocking finding · the test writer corrects it now · {UNNEEDED}", MARK)

    def test_findings_about_tests_and_code_name_both_writers(self):
        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [IN_TEST, SECOND],
                                         {"test_changes_required": True})]}, stop="TEST_IMPLEMENTATION")
        self.assertEqual(self.one_summary(output), "[VERRUN] 2 blocking findings · the test writer and the developer "
                                                   f"correct them now · {UNNEEDED}", MARK)

    def test_a_documentation_task_names_the_documentation_writer(self):
        with patch.object(Workflow, "implementation_role", return_value="documentation"):
            output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING, SECOND])]}, stop="IMPLEMENTATION")
        self.assertEqual(self.one_summary(output), "[VERRUN] 2 blocking findings · the documentation writer corrects "
                                                   f"them now · {UNNEEDED}", MARK)

    def test_a_security_review_gets_its_own_line(self):
        defect = {"text": "Header logged unmasked", "severity": "blocking", "security": True}
        output, _ = self.run_to({SECURITY: [("CHANGES_REQUIRED", REPORT, [defect])]}, stop="IMPLEMENTATION",
                                risk="security")
        self.assertIn(f"  - blocking (security): {defect['text']}", output.splitlines(), MARK)
        self.assertEqual(self.one_summary(output),
                         f"[VERRUN] 1 blocking finding · the developer corrects it now · {UNNEEDED}", MARK)

    def test_an_approval_with_a_blocking_finding_gets_the_line(self):
        output, _ = self.run_to({CODE: [("APPROVED", REPORT, [BLOCKING, NOTE])]}, stop="IMPLEMENTATION")
        self.assertIn("[VERRUN] final-review · a blocking finding: counted as CHANGES_REQUIRED", output.splitlines(),
                      f"{MARK} today's line stays")
        self.assertEqual(self.one_summary(output),
                         f"[VERRUN] 1 blocking finding, 1 note · the developer corrects it now · {UNNEEDED}", MARK)

    def test_a_review_asking_for_changes_with_no_finding_says_so(self):
        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, None)]}, stop="IMPLEMENTATION")
        self.assertEqual(self.one_summary(output), "[VERRUN] 0 blocking findings · the developer corrects what the "
                                                   f"report asks for now · {UNNEEDED}", MARK)

    def test_only_notes_get_no_line(self):
        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [NOTE])]})
        self.assertIsNone(error, f"{MARK} {error}")
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} notes do not stop a task")
        self.assertIn(f"  - note: {NOTE['text']}", output.splitlines(), f"{MARK} the note is shown as today")
        self.assertEqual(self.summaries(output), [], f"{MARK} nothing is corrected, so nothing is counted")

    def test_a_blocked_and_an_unverified_review_get_no_line(self):
        for verdict in ("BLOCKED", "UNVERIFIED"):
            with self.subTest(verdict=verdict):
                self.setUp()
                output, error = self.run_to({CODE: [(verdict, REPORT, None)]})
                self.assertIsInstance(error, Blocked, f"{MARK} the task stops as today")
                self.assertEqual(self.summaries(output), [], MARK)

    def test_a_failed_check_is_corrected_without_the_line(self):
        self.quality.green_queue = [False, True]
        output, error = self.run_to({}, stop="FINAL_REVIEW")
        self.assertEqual(self.summaries(output), [], f"{MARK} a correction after failed checks has no review to count")


class LimitsTest(Shown):
    def test_a_reached_correction_limit_says_that_no_correction_is_left(self):
        self.cfg["verrun"]["max_correction_iterations"] = 0
        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]})
        self.assertIn("Correction limit reached", str(error), f"{MARK} the stop is today's")
        self.assertEqual(self.one_summary(output), "[VERRUN] 1 blocking finding · no correction is left", MARK)
        self.assertNotIn(UNNEEDED, output, f"{MARK} a person is needed now")

    def test_a_reached_call_limit_says_that_no_model_call_is_left(self):
        def limit():
            self.flow.call_limit = self.flow.calls_made() + 1  # the final review fits, and nothing after it

        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, before=limit)
        self.assertIsInstance(error, LimitReached, f"{MARK} the run stops on the typed limit: {error}")
        self.assertEqual(self.one_summary(output), "[VERRUN] 1 blocking finding · no model call is left", MARK)
        self.assertNotIn(UNNEEDED, output, MARK)

    def test_a_round_for_both_writers_that_does_not_fit_is_said_once(self):
        def limit():
            self.flow.call_limit = self.flow.calls_made() + 2  # the final review and one writer, not the round of three

        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [IN_TEST, SECOND],
                                             {"test_changes_required": True})]}, before=limit)
        self.assertIsInstance(error, LimitReached, f"{MARK} {error}")
        self.assertEqual(self.one_summary(output), "[VERRUN] 2 blocking findings · no model call is left", MARK)
        self.assertEqual(self.flow.data["refused_batch"]["calls"], 3, f"{MARK} the refused round is saved as today")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW", f"{MARK} the task is not moved")

    def test_calls_beyond_the_approved_ones_wait_for_the_owners_yes(self):
        def approved_calls():
            made = {}
            for stage, _ in self.calls():
                made[stage] = made.get(stage, 0) + 1
            # Every call so far and the final review were approved with the scope; a correction was not.
            self.flow.data["model_calls"] = {"planned": {**made, "final-review": 1}, "started": dict(made), "extra": 0}

        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING, SECOND])]}, before=approved_calls)
        self.assertIsInstance(error, Unauthorized, f"{MARK} without a yes no extra call starts: {error}")
        self.assertEqual(self.one_summary(output), "[VERRUN] 2 blocking findings · the developer corrects them · your "
                                                   "yes to more model calls comes first", MARK)
        self.assertNotIn(UNNEEDED, output, MARK)

    def test_an_automatic_run_says_what_its_own_answer_will_be(self):
        def automatic(answer):
            def set_up():
                self.flow.data["model_calls"] = {"planned": {"final-review": 1}, "started": {}, "extra": 0}
                self.flow.auto, self.flow.extra_allowed = True, lambda calls: asked.append(calls) or answer
                self.flow.more_calls = lambda calls, reason, approved: answer
            return set_up

        for answer, ending in ((True, f"the developer corrects it now · {UNNEEDED}"),
                               (False, "the developer corrects it · your yes to more model calls comes first")):
            with self.subTest(answer=answer):
                self.setUp()
                asked = []
                output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, stop="IMPLEMENTATION",
                                        before=automatic(answer))
                self.assertEqual(self.one_summary(output), f"[VERRUN] 1 blocking finding · {ending}", MARK)
                self.assertEqual(asked, [2], f"{MARK} the correction and the final review it needs again")

    def test_an_automatic_run_that_stops_on_its_limit_says_that_no_model_call_is_left(self):
        def set_up():
            self.flow.data["model_calls"] = {"planned": {"final-review": 1}, "started": {}, "extra": 0}
            self.flow.auto, self.flow.extra_allowed = True, lambda calls: False
            self.flow.call_limit = self.flow.calls_made() + 2  # the review and the correction fit, the next review not

        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, before=set_up)
        self.assertEqual(self.one_summary(output), "[VERRUN] 1 blocking finding · no model call is left", MARK)


class PlanReviewLineTest(Shown):
    BOTH = {TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING, SECOND])], ARCHITECT: [("APPROVED", CLEAN, [NOTE])]}

    def test_the_findings_of_every_reviewer_are_counted_in_one_line_for_the_orchestrator(self):
        output, error = self.plan(deepcopy(self.BOTH))
        self.assertIsNone(error, f"{MARK} {error}")
        lines = output.splitlines()
        at = lines.index(self.one_summary(output))
        self.assertEqual(lines[at], "[VERRUN] 2 blocking findings, 1 note · the orchestrator revises the plan now · "
                                    f"{UNNEEDED}", MARK)
        # The reviewers answer in parallel, so either can be printed last: the line follows both of them.
        self.assertIn(lines[at - 1], (f"  - note: {NOTE['text']}", f"  - blocking: {SECOND['text']}"),
                      f"{MARK} directly after the last reviewer's findings")
        last = max(index for index, line in enumerate(lines) if line.startswith(("[TESTER]", "[ARCHITECT]")))
        self.assertLess(last, at, f"{MARK} after the findings of every reviewer")
        self.assertEqual(lines[at + 1], "[VERRUN] CHANGES_REQUIRED · Reconcile independent findings into the revised plan",
                         f"{MARK} directly before the task moves")

    def test_going_on_from_the_stop_does_not_say_the_line_again(self):
        self.plan(deepcopy(self.BOTH))
        self.assertEqual(self.flow.data["stage"], "CHANGES_REQUIRED", f"{MARK} fixture")
        output, error = self.step(self.flow.advance)
        self.assertIsNone(error, f"{MARK} {error}")
        self.assertEqual(self.summaries(output), [], f"{MARK} the revised plan was approved, and nothing is counted twice")

    def test_a_review_asking_for_changes_with_no_finding_counts_zero(self):
        output, _ = self.plan({TESTER: [("CHANGES_REQUIRED", REPORT, None)]}, terminal=True)
        self.assertEqual(self.one_summary(output),
                         f"[VERRUN] 0 blocking findings · the orchestrator revises the plan now · {UNNEEDED}", MARK)
        self.assertIn(f"{TAG}[VERRUN]{RESET} 0 blocking findings", output, f"{MARK} a count of nothing is not bold")

    def test_a_blocked_and_an_unverified_plan_review_get_no_line(self):
        for verdict in ("BLOCKED", "UNVERIFIED"):
            with self.subTest(verdict=verdict):
                self.setUp()
                output, error = self.plan({TESTER: [(verdict, REPORT, [BLOCKING])]})
                self.assertIsInstance(error, Blocked, f"{MARK} the task stops as today")
                self.assertEqual(self.summaries(output), [], MARK)

    def test_the_last_plan_revision_says_that_no_correction_is_left(self):
        self.cfg["verrun"]["max_correction_iterations"] = 0
        rejected = ("CHANGES_REQUIRED", REPORT, [BLOCKING])
        open_item = {"id": "TR-001", "status": "unresolved", "evidence": "The same plan defect remains."}
        repeated = ("CHANGES_REQUIRED", REPORT, [], {"previous_findings": [open_item]})
        output, error = self.plan({TESTER: [rejected], ("rereview", "tester"): [repeated]}, stop=None)
        self.assertIn("Plan revision limit reached", str(error), f"{MARK} the stop is today's")
        first, second = self.summaries(output)
        self.assertEqual(first, f"[VERRUN] 1 blocking finding · the orchestrator revises the plan now · {UNNEEDED}", MARK)
        self.assertEqual(second, "[VERRUN] 1 blocking finding · no correction is left", MARK)

    def test_a_reached_call_limit_says_that_no_model_call_is_left(self):
        def limit():
            self.flow.call_limit = self.flow.calls_made() + 2  # the two reviews fit, the revision does not

        output, _ = self.plan({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, before=limit)
        self.assertEqual(self.one_summary(output), "[VERRUN] 1 blocking finding · no model call is left", MARK)

    def test_a_revision_beyond_the_approved_calls_waits_for_the_owners_yes(self):
        def approved_calls():
            self.flow.data["model_calls"] = {"planned": {"plan": 1, "review": 2}, "started": {"plan": 1}, "extra": 0}

        output, error = self.plan({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, before=approved_calls, stop=None)
        self.assertIsInstance(error, Unauthorized, f"{MARK} {error}")
        self.assertEqual(self.one_summary(output), "[VERRUN] 1 blocking finding · the orchestrator revises the plan · "
                                                   "your yes to more model calls comes first", MARK)


class TerminalTest(Shown):
    SCRIPT = {CODE: [("CHANGES_REQUIRED", REPORT, [NOTE, BLOCKING, SECOND])]}

    def test_the_blocking_findings_and_their_count_are_bold_and_the_rest_is_not(self):
        output, _ = self.run_to(deepcopy(self.SCRIPT), stop="IMPLEMENTATION", terminal=True)
        lines = output.splitlines()
        for item in (BLOCKING, SECOND):
            self.assertIn(f"  - {BOLD_YELLOW}blocking{RESET}: {BOLD}{item['text']}{RESET}", lines,
                          f"{MARK} the word is bold yellow and the text bold")
        self.assertIn(f"  - note: {NOTE['text']}", lines, f"{MARK} a note keeps the terminal's own colour")
        self.assertIn("  Review findings:", lines, f"{MARK} the heading is plain")
        self.assertIn("  Reviewer report REPORT-SENTINEL.", lines, f"{MARK} the report is plain")
        self.assertIn(f"{TAG}[VERRUN]{RESET} {BOLD_YELLOW}2{RESET} blocking findings, 1 note · the developer corrects "
                      f"them now · {UNNEEDED}", lines, f"{MARK} only the number is bold")

    def test_the_verdict_of_a_result_line_is_bold(self):
        output, _ = self.run_to(deepcopy(self.SCRIPT), stop="IMPLEMENTATION", terminal=True)
        line = next(line for line in output.splitlines() if "CHANGES_REQUIRED" in line)
        start = f"{TAG}[MODEL]{RESET} final-review · {BOLD_YELLOW}CHANGES_REQUIRED{RESET} · "
        self.assertTrue(line.startswith(start), f"{MARK} {line!r}")
        self.assertNotIn("\x1b", line[len(start):], f"{MARK} the seconds and the path stay plain")

    def test_blocked_and_unverified_are_bold_red(self):
        for verdict in ("BLOCKED", "UNVERIFIED"):
            with self.subTest(verdict=verdict):
                self.setUp()
                output, _ = self.run_to({CODE: [(verdict, REPORT, None)]}, terminal=True)
                self.assertIn(f"{TAG}[MODEL]{RESET} final-review · {BOLD_RED}{verdict}{RESET} · ", output, MARK)

    def test_a_plan_reviewers_own_line_has_its_verdict_bold(self):
        output, _ = self.plan({TESTER: [("CHANGES_REQUIRED", REPORT, [BLOCKING])]}, terminal=True)
        self.assertIn(f"{TAG}[TESTER]{RESET} {BOLD_YELLOW}CHANGES_REQUIRED{RESET} · ", output, MARK)
        self.assertIn(f"{TAG}[ARCHITECT]{RESET} APPROVED · ", output, f"{MARK} an approval is as it was")
        self.assertIn(f"{TAG}[VERRUN]{RESET} \x1b[33mCHANGES_REQUIRED{RESET} · Reconcile", output,
                      f"{MARK} the line of the task's stage keeps the colour it has today, which is not bold")

    def test_a_pipe_gets_the_same_words_and_no_escape_sequence(self):
        piped, _ = self.run_to(deepcopy(self.SCRIPT), stop="IMPLEMENTATION")
        self.assertNotIn("\x1b", piped, f"{MARK} no escape sequence in a pipe")
        self.setUp()
        shown, _ = self.run_to(deepcopy(self.SCRIPT), stop="IMPLEMENTATION", terminal=True)
        self.assertIn(BOLD_YELLOW, shown, f"{MARK} fixture: the terminal has colour")
        same = lambda text: [re.sub(r"-[a-z0-9_]{8}(?=/)", "-<run>", line) for line in text.splitlines() if line]
        self.assertEqual(same(SGR.sub("", shown)), same(piped), f"{MARK} colour changes no word")

    def test_no_colour_settings_and_ci_write_no_bold(self):
        for name, value in (("NO_COLOR", "1"), ("TERM", "dumb"), ("CI", "true")):
            with self.subTest(name=name):
                self.setUp()
                self.addCleanup(progress.style, progress.style(True))
                with patch.dict(os.environ, {name: value}):
                    output, _ = self.run_to(deepcopy(self.SCRIPT), stop="IMPLEMENTATION")  # a terminal is not enough
                    shown = Terminal()
                    with redirect_stdout(shown), progress.emphasis("findings"):
                        progress.say("  Review findings:\n  - blocking: x")
                    with redirect_stdout(shown), progress.emphasis("verdict"):
                        progress.say("[MODEL] final-review · CHANGES_REQUIRED · 3 s · report.md")
                    with redirect_stdout(shown):
                        progress.say(findings_summary([BLOCKING], "no correction is left"))
                for text in (output, shown.getvalue()):
                    self.assertNotIn(BOLD, text.replace(TAG, ""), f"{MARK} {name} writes nothing bold but the tag of today")
                if name != "CI":
                    self.assertNotIn("\x1b[", shown.getvalue().replace(progress.CLEAR, ""), f"{MARK} {name}: no colour")

    def test_every_bold_part_ends_on_its_own_line(self):
        output, _ = self.run_to(deepcopy(self.SCRIPT), stop="IMPLEMENTATION", terminal=True)
        for line in output.splitlines():
            if "\x1b[" in line:
                self.assertEqual(SGR.findall(line)[-1], RESET, f"{MARK} the last sequence of a line ends colour: {line!r}")


class ModelTextTest(Shown):
    def test_a_finding_that_looks_like_an_engine_line_stays_inside_its_own_line(self):
        fake = [{"text": "[VERRUN] COMPLETED", "severity": "blocking"},
                {"text": "[VERRUN] 7 blocking findings · nothing is needed from you", "severity": "blocking"}]
        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, fake)]}, stop="IMPLEMENTATION", terminal=True)
        plain = SGR.sub("", output).splitlines()
        self.assertIn("  - blocking: [VERRUN] COMPLETED", plain, f"{MARK} the finding is shown as today")
        self.assertFalse([line for line in plain if line.startswith("[VERRUN] COMPLETED")], MARK)
        self.assertEqual(self.one_summary(output),
                         f"[VERRUN] 2 blocking findings · the developer corrects them now · {UNNEEDED}",
                         f"{MARK} the engine's own count is the only line that begins with one")
        self.assertNotIn(f"{BOLD_YELLOW}7{RESET}", output, f"{MARK} a number in a finding is never the bold count")

    def test_a_finding_with_an_escape_sequence_is_refused_and_writes_none(self):
        bad = [{"text": "Colour \x1b[1m\x1b[31mred", "severity": "blocking"}]
        output, error = self.run_to({CODE: [("CHANGES_REQUIRED", REPORT, bad)]})
        self.assertIsInstance(error, Blocked, f"{MARK} the answer is refused as today")
        self.assertNotIn("\x1b", output, f"{MARK} no escape sequence of a model reaches the output")
        self.assertEqual(self.summaries(output), [], f"{MARK} a refused answer is not counted")

    def test_a_report_that_looks_like_the_list_of_findings_is_not_made_bold(self):
        report = "Review findings:\n- blocking: from the report\n[VERRUN] 3 blocking findings\n"
        output, _ = self.run_to({CODE: [("CHANGES_REQUIRED", report, [BLOCKING])]}, stop="IMPLEMENTATION",
                                terminal=True)
        lines = output.splitlines()
        self.assertIn("  - blocking: from the report", lines, f"{MARK} the report's own line is plain")
        self.assertIn("  [VERRUN] 3 blocking findings", lines, f"{MARK} and so is its count")
        self.assertIn(f"  - {BOLD_YELLOW}blocking{RESET}: {BOLD}{BLOCKING['text']}{RESET}", lines,
                      f"{MARK} the engine's list is marked")


class EmphasisTest(unittest.TestCase):
    """progress.emphasis by itself, on a terminal with colour."""

    def setUp(self):
        self.addCleanup(progress.style, progress.style(True))
        clean = {name: value for name, value in os.environ.items()
                 if name not in {"NO_COLOR", "TERM", *progress.CI_VARIABLES}}
        environment = patch.dict(os.environ, clean, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def said(self, text, kind=None):
        output = Terminal()
        with redirect_stdout(output):
            if kind:
                with progress.emphasis(kind):
                    progress.say(text)
            else:
                progress.say(text)
        return CONTROL.sub("", output.getvalue()).rstrip("\n")

    def test_the_lines_of_today_are_painted_as_today_outside_emphasis(self):
        self.assertEqual(self.said("[MODEL] review · CHANGES_REQUIRED · 3 s · r.md"),
                         f"{TAG}[MODEL]{RESET} review · \x1b[33mCHANGES_REQUIRED{RESET} · 3 s · r.md", MARK)
        self.assertEqual(self.said("  Review findings:\n  - blocking: x"), "  Review findings:\n  - blocking: x", MARK)

    def test_a_verdict_word_later_in_a_result_line_is_left_alone(self):
        self.assertEqual(self.said("[MODEL] review · APPROVED · 3 s · BLOCKED/report.md", "verdict"),
                         f"{TAG}[MODEL]{RESET} review · \x1b[32mAPPROVED{RESET} · 3 s · BLOCKED/report.md", MARK)

    def test_the_count_is_bold_only_at_the_start_of_the_engines_own_line(self):
        self.assertEqual(self.said("[VERRUN] 12 blocking findings · no correction is left"),
                         f"{TAG}[VERRUN]{RESET} {BOLD_YELLOW}12{RESET} blocking findings · no correction is left", MARK)
        self.assertEqual(self.said("[VERRUN] 2 earlier model calls were interrupted"),
                         f"{TAG}[VERRUN]{RESET} 2 earlier model calls were interrupted", MARK)

    def test_emphasis_belongs_to_the_thread_that_set_it_and_ends_with_its_block(self):
        inside, leave, seen = threading.Event(), threading.Event(), {}

        def reviewer():
            with progress.emphasis("verdict"):
                inside.set()
                leave.wait(5)
                seen["reviewer"] = self.said("[MODEL] review · BLOCKED · 3 s · r.md", "verdict")

        thread = threading.Thread(target=reviewer)
        thread.start()
        self.assertTrue(inside.wait(5), f"{MARK} fixture: the other thread is inside its block")
        plain = self.said("[MODEL] review · CHANGES_REQUIRED · 3 s · r.md")
        leave.set()
        thread.join(5)
        self.assertNotIn(BOLD_YELLOW, plain, f"{MARK} another thread's block does not mark this thread's line")
        self.assertIn(f"{BOLD_RED}BLOCKED{RESET}", seen["reviewer"], MARK)
        with progress.emphasis("findings"):
            with progress.emphasis("verdict"):
                pass
            self.assertIn(BOLD_YELLOW, self.said("  - blocking: x", "findings"), f"{MARK} an inner block restores the outer")
        self.assertNotIn(BOLD, self.said("  - blocking: x"), f"{MARK} nothing is left after the block")


if __name__ == "__main__":
    unittest.main()
