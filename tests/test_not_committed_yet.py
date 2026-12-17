"""F058: an approved candidate that is not committed yet says so, and names the command that commits it.

The real CLI runs in the synthetic repository of the other suites, with fake agents and gates: no model,
no Maven, no remote.
"""
import json
import shutil
from unittest.mock import patch

import test_auto_run as automatic
import test_commit as committing
import test_presentation as presentation
from verrun import main as app
from verrun import commit, worktree
from verrun.core import VerrunError

BRANCH = committing.BRANCH
NOTICE = "[VERRUN] F001 is approved but not committed. Commit it with: ./verrun commit F001"
RETRY = "[VERRUN] Nothing was committed. Commit it with: ./verrun commit F001"
PREFIX = "Not committed yet. "
TODAY = ("Commit the candidate on a branch of its own, or apply it yourself. Nothing is merged "
         "or pushed for you.")
TEXTS = ("approved but not committed", "Not committed yet.", "Nothing was committed")
QUESTION = "Create this branch and commit?"


def last_line(output):
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


class Interrupting(list):
    """The questions the fixture records: Ctrl-C while the owner is asked to create the branch."""

    def append(self, item):
        super().append(item)
        if isinstance(item, str) and QUESTION in item:
            raise KeyboardInterrupt


class NotCommitted(committing.Committing):
    def awaiting_final_approval(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")

    def next_step(self):
        return json.loads(self.ok("status", "F001", "--json"))["tasks"][0]["next"]

    def commands(self):
        path = (self.flow().state.directory / "candidate.diff").relative_to(self.root).as_posix()
        return ["./verrun diff F001", "./verrun commit F001", f"git apply --check {path}"]


class FinalApprovalTest(NotCommitted):
    def test_y_at_the_final_approval_ends_with_the_not_committed_line_and_makes_no_branch(self):
        self.awaiting_final_approval()
        self.answer = True
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", BRANCH))
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(output.count(NOTICE), 1, "[F058 regression] y says once that nothing is committed")
        self.assertEqual(last_line(output), NOTICE, "[F058 regression] the not-committed line is the last line")

    def test_c_at_the_final_approval_commits_and_says_nothing_about_a_missing_commit(self):
        self.awaiting_final_approval()
        self.answer = "commit"
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", BRANCH))
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn(BRANCH, self.branches())
        self.assertNotIn("approved but not committed", output + self.err.getvalue())


class NoOfferTest(NotCommitted):
    committed = False

    def test_no_commit_offered_means_no_not_committed_line(self):
        self.awaiting_final_approval()
        self.answer = True
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", None))
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertNotIn("approved but not committed", output + self.err.getvalue())


class InteractiveRunTest(NotCommitted):
    def setUp(self):
        super().setUp()
        self.place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, self.place.parent, ignore_errors=True)
        self.screen = presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"})

    def test_y_at_the_end_of_an_interactive_run_puts_the_line_after_the_worktree_reminder(self):
        self.refined()
        self.look, self.answer = "\n", True
        output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.offers[-1], ("final", BRANCH))
        self.assertNotIn(BRANCH, self.branches())
        reminder = "The IDE worktree is still there"
        self.assertIn(reminder, output)
        self.assertIn(NOTICE, output, "[F058 regression] the run says the candidate is not committed")
        self.assertEqual(output.count(NOTICE), 1, "[F058 regression] said once, not by approve and the run both")
        self.assertLess(output.index(reminder), output.index(NOTICE), "[F058 regression] after the worktree line")
        self.assertEqual(last_line(output), NOTICE, "[F058 regression] the not-committed line is the last line")


class StatusTest(NotCommitted):
    def test_status_of_an_uncommitted_completed_task_says_not_committed_yet(self):
        self.completed()
        step = self.next_step()
        self.assertEqual(step["text"], PREFIX + TODAY, "[F058 regression] the Next text starts with Not committed yet.")
        self.assertEqual(step["commands"], self.commands())
        status = self.ok("status", "F001")
        self.assertIn("Not committed yet.", status, "[F058 regression] the status says it is not committed yet")
        self.assertIn("Completed, the candidate diff is ready for you to apply", status)

    def test_status_of_a_committed_task_does_not_say_not_committed_yet(self):
        self.completed()
        self.ok("commit", "F001")
        self.assertNotIn("Not committed yet.", self.ok("status", "F001"))
        self.assertNotIn("Not committed yet.", self.next_step()["text"])

    def test_status_keeps_todays_next_text_when_git_cannot_be_read(self):
        self.completed()
        commands = self.commands()
        with patch.object(commit, "recorded", side_effect=VerrunError("git is unreadable")):
            step = self.next_step()
            status = self.ok("status", "F001")
        self.assertEqual(step, {"text": TODAY, "commands": commands})
        self.assertNotIn("Not committed yet.", status)


class CommitQuestionTest(NotCommitted):
    def test_no_at_the_commit_question_says_nothing_was_committed_and_names_the_command(self):
        self.completed()
        self.look = "\n"
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn("Nothing was created.", output)
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(output.count(RETRY), 1, "[F058 regression] no says once that nothing was committed")
        self.assertEqual(last_line(output), RETRY, "[F058 regression] the nothing-committed line is the last line")

    def test_ctrl_c_at_the_commit_question_says_nothing_was_committed(self):
        self.completed()
        self.look = "y\n"
        self.questions = Interrupting(self.questions)
        try:
            code, output = self.cli("commit", "F001")
        except KeyboardInterrupt:
            self.fail("[F058 regression] Ctrl-C at the commit question escapes without saying nothing was committed")
        self.assertTrue(any(QUESTION in str(question) for question in self.questions), "the question was asked")
        self.assertEqual(code, 130, "[F058 regression] Ctrl-C ends the command as an interrupt")
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(output.count(RETRY), 1, "[F058 regression] Ctrl-C says once that nothing was committed")
        self.assertEqual(last_line(output), RETRY, "[F058 regression] the nothing-committed line is the last line")


class AutomaticTest(automatic.AutoRun):
    def test_an_automatic_run_that_commits_prints_none_of_these_lines(self):
        code, output = self.auto(*automatic.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertTrue(self.committed())
        for text in TEXTS:
            self.assertNotIn(text, output)

    def test_y_in_an_automatic_run_asked_of_the_person_ends_with_the_line_after_the_stop(self):
        self.providers.detail.update(risk="deep", pipeline="standard")
        self.registered()
        self.terminal, self.answer = True, True
        code, output = self.cli("run", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output + self.err.getvalue())
        self.assertEqual([kind for kind, _, _ in self.asked], ["baseline", "plan", "final"])
        self.assertEqual(self.offers[-1], ("final", BRANCH))
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertFalse(self.committed())
        stop = "Automatic run stopped for you at F001"
        self.assertIn(stop, output)
        self.assertIn(NOTICE, output, "[F058 regression] the automatic run says the candidate is not committed")
        self.assertEqual(output.count(NOTICE), 1, "[F058 regression] said once")
        self.assertLess(output.index(stop), output.index(NOTICE), "[F058 regression] after the automatic run's stop")
        self.assertEqual(last_line(output), NOTICE, "[F058 regression] the not-committed line is the last line")
