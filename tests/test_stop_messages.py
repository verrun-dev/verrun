"""Three stop messages that say how to go on: approve on an interrupted task, a duplicate task and a held lock.

Synthetic repository of the other suites, fake agents and gates: no model, no network and no provider CLI.
"""
import json
import os
import unittest
from unittest.mock import patch

import test_presentation as presentation
from verrun import main as app
from verrun.core import Blocked, State

MARK = "[F036 regression]"
PLAIN = "Another controller owns this task"
TITLE = "Keep path encoding stable"


class StopMessages(presentation.Presentation):
    def state_file(self):
        return self.root / ".verrun/local/F001/state.json"

    def lock_file(self):
        return self.root / ".verrun/local/F001/lock"

    def awaiting_plan_approval(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} fixture")

    def awaiting_final_approval(self):
        self.awaiting_plan_approval()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} fixture")

    def refused_approval(self):
        """approve on the task as it is stored: the Blocked text, with every approval question recorded."""
        asked = []
        before = self.state_file().read_bytes()
        flow = self.flow()
        with patch("verrun.main.terminal_confirm", side_effect=lambda *a, **k: asked.append(a) or True):
            with self.assertRaises(Blocked, msg=f"{MARK} approve still stops") as caught:
                app.approval_boundary(flow)
        self.assertEqual(asked, [], f"{MARK} nobody is asked to approve from an interrupted stage")
        self.assertEqual(self.state_file().read_bytes(), before, f"{MARK} nothing is approved or moved")
        return str(caught.exception)


class ApproveStopTest(StopMessages):
    def test_a_task_paused_at_the_final_approval_names_resume(self):
        self.awaiting_final_approval()
        self.ok("pause", "F001")
        text = self.refused_approval()
        self.assertIn("resume F001", text, f"{MARK} the command that asks again")
        self.assertIn("paused", text, f"{MARK} where the task stands")
        self.assertIn("final approval", text, f"{MARK} which approval waits")
        self.assertNotIn("status F001", text, f"{MARK} an approval waits, so resume, not status")

    def test_a_task_paused_at_the_plan_approval_names_resume(self):
        self.awaiting_plan_approval()
        self.ok("pause", "F001")
        text = self.refused_approval()
        self.assertIn("resume F001", text, f"{MARK} the command that asks again")
        self.assertIn("plan approval", text, f"{MARK} which approval waits")

    def test_a_task_interrupted_at_a_stage_without_an_approval_names_status(self):
        self.awaiting_plan_approval()
        data = json.loads(self.state_file().read_text())
        data.update(stage="PAUSED", resume_stage="IMPLEMENTATION")
        self.state_file().write_text(json.dumps(data))
        text = self.refused_approval()
        self.assertIn("status F001", text, f"{MARK} where to see what the task waits for")
        self.assertNotIn("resume F001", text, f"{MARK} no approval waits there")

    def test_a_cancelled_task_that_was_only_registered_names_status_and_raises_blocked(self):
        self.ok("new", "bug", TITLE)
        self.ok("cancel", "F001")
        self.assertEqual((self.state()["stage"], self.state()["resume_stage"]), ("CANCELLED", "BACKLOG"),
                         f"{MARK} fixture")
        text = self.refused_approval()
        self.assertIn("status F001", text, f"{MARK} a registered task waits for no approval here")

    def test_the_approve_command_on_a_paused_task_names_resume_and_approves_nothing(self):
        self.awaiting_final_approval()
        self.ok("pause", "F001")
        approvals = self.state()["approvals"]
        self.asked.clear()
        code, output = self.cli("approve", "F001")
        error = self.err.getvalue()
        self.assertEqual(code, 1, f"{MARK} approve still stops: {output}{error}")
        self.assertIn("resume F001", error, f"{MARK} the command that asks again")
        self.assertEqual((self.state()["stage"], self.state()["approvals"], self.asked),
                         ("PAUSED", approvals, []), f"{MARK} nothing is approved and nobody is asked")


class DuplicateStopTest(StopMessages):
    def duplicate_line(self, text):
        code, output = self.cli("new", "bug", text)
        self.assertEqual(code, 0, f"{MARK} a duplicate is no error: {output}{self.err.getvalue()}")
        lines = [line for line in output.splitlines() if "duplicate of existing task" in line]
        self.assertEqual(len(lines), 1, f"{MARK} one duplicate line: {output}")
        self.assertIn("F001", lines[0], f"{MARK} the existing task")
        return lines[0]

    def test_a_cancelled_title_starts_a_new_task_without_changing_the_old_one(self):
        self.ok("new", "bug", TITLE)
        self.ok("cancel", "F001")
        directory = self.root / ".verrun/local/tasks/F001"
        history = [self.state_file(), directory / "SPEC.md", directory / "intake.json"]
        before = [path.read_bytes() for path in history]
        output = self.ok("new", "bug", TITLE + ".\n\nAlso for names with spaces.")
        self.assertIn("F002 · registered", output)
        self.assertIn("replaces cancelled F001", output)
        self.assertEqual([path.read_bytes() for path in history], before)
        self.assertEqual(self.flow("F002").data["stage"], "BACKLOG")
        self.assertEqual(self.providers.seen, [])

    def test_multiple_cancellations_do_not_hide_a_later_open_duplicate(self):
        for key in ("F001", "F002"):
            self.ok("new", "bug", TITLE)
            self.ok("cancel", key)
        output = self.ok("feature", TITLE)
        self.assertIn("F003 · registered", output)
        self.assertIn("replaces cancelled F002", output)
        code, output = self.cli("new", "bug", TITLE + ".\nDifferent details", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("F003 · duplicate of existing task", output)
        self.assertFalse((self.root / ".verrun/local/tasks/F004").exists())
        self.assertEqual(self.providers.seen, [])

    def test_describe_also_ignores_cancelled_duplicates_before_the_questions(self):
        self.ok("new", "bug", TITLE)
        self.ok("cancel", "F001")
        self.terminal = True
        with patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app.use_case_editor, "describe", return_value=TITLE), \
                patch.object(app, "start", return_value=0):
            self.assertIn("F002 · registered", self.ok("new", "bug", TITLE, "--describe"))
            with self.assertRaisesRegex(Blocked, "F002 already has this first line"):
                self.cli("new", "bug", TITLE, "--describe")

    def test_cancellation_must_belong_to_the_matching_id(self):
        self.ok("new", "bug", TITLE)
        self.ok("cancel", "F001")
        self.state_file().write_text(json.dumps(dict(self.state(), task_id="F012")))
        with self.assertRaisesRegex(Blocked, "State task ID mismatch"):
            self.cli("new", "bug", TITLE)
        self.assertFalse((self.root / ".verrun/local/tasks/F002").exists())

    def test_replacement_cannot_reuse_an_id_with_orphaned_state(self):
        self.ok("new", "bug", TITLE)
        self.ok("cancel", "F001")
        (self.root / ".verrun/local/F002").mkdir()
        self.assertIn("F003 · registered", self.ok("new", "bug", TITLE))
        self.assertFalse((self.root / ".verrun/local/tasks/F002").exists())

    def test_the_same_first_line_after_a_completed_task_asks_for_another_first_line(self):
        self.completed()
        line = self.duplicate_line(TITLE + ".")
        self.assertIn("same first line", line, f"{MARK} which part matched")
        self.assertIn("COMPLETED", line, f"{MARK} the status of the existing task")
        self.assertIn("different first line", line, f"{MARK} how a new task can be made")

    def test_an_open_duplicate_shows_its_status_without_the_note(self):
        self.ok("new", "bug", TITLE)
        line = self.duplicate_line(TITLE + ".")
        self.assertIn("BACKLOG", line, f"{MARK} the status of the existing task")
        self.assertNotIn("different first line", line, f"{MARK} an open task is continued, not replaced")

    def test_the_same_whole_text_says_same_text(self):
        self.ok("new", "bug", TITLE)
        line = self.duplicate_line("  " + TITLE + " \n")
        self.assertIn("same text", line, f"{MARK} the whole text matched, surrounding whitespace aside")
        self.assertNotIn("same first line", line, f"{MARK} the whole text is the closer match")


class LockOwnerTest(StopMessages):
    def setUp(self):
        super().setUp()
        self.ok("new", "bug", TITLE)
        self.task = self.flow().task
        self.directory = self.root / ".verrun/local/F001"

    def holder(self, command=None):
        state = State(self.directory, self.task)
        state.command = command
        return state

    def refused(self):
        with self.assertRaises(Blocked, msg=f"{MARK} a second controller is refused") as caught:
            with State(self.directory, self.task).lock():
                pass
        return str(caught.exception)

    def test_a_refused_controller_names_the_holder(self):
        with self.holder("resume").lock():
            record = self.lock_file().read_text()
            self.assertIn("resume F001", record, f"{MARK} the holder records its command and task")
            self.assertIn(str(os.getpid()), record, f"{MARK} the holder records its process")
            text = self.refused()
        self.assertTrue(text.startswith(PLAIN), f"{MARK} the message keeps its start: {text}")
        self.assertIn("verrun resume F001", text, f"{MARK} which command holds the task")
        self.assertIn(str(os.getpid()), text, f"{MARK} which process holds the task")
        self.assertRegex(text, r"since (?:[01]\d|2[0-3]):[0-5]\d UTC", f"{MARK} since when")
        self.assertEqual(self.lock_file().read_text(), "", f"{MARK} no stale record after release")

    def test_a_hyphenated_command_is_recorded_and_named(self):
        with self.holder("review-plan").lock():
            text = self.refused()
        self.assertIn("review-plan F001", text, f"{MARK} every subcommand that takes the lock is named")

    def test_a_refused_controller_leaves_the_record_of_the_holder_as_it_is(self):
        with self.holder("resume").lock():
            before = self.lock_file().read_bytes()
            self.refused()
            self.assertEqual(self.lock_file().read_bytes(), before, f"{MARK} the refused controller writes nothing")

    def test_a_holder_without_a_command_leaves_no_record_and_gives_the_plain_message(self):
        with self.holder().lock():
            self.assertEqual(self.lock_file().read_bytes(), b"", f"{MARK} no record without a command")
            self.assertEqual(self.refused(), PLAIN, f"{MARK} a missing record gives the plain message")

    def test_a_forged_or_garbage_record_gives_exactly_the_plain_message(self):
        forged = [b"abc resume F001 ttys010 10:54 UTC\n", b"89682 erase F001 ttys010 10:54 UTC\n",
                  b"89682 resume F001 ttys010 25:61 UTC\n", b"89682 resume X1 ttys010 10:54 UTC\n",
                  b"junk\n", b"89682 resume F001 --private-description 10:54 UTC\n",
                  b"89682 resume F001 " + b"a" * 300 + b" 10:54 UTC\n",
                  "89682 resume F001 ttyé 10:54 UTC\n".encode(), b"89682 resume F001 \xff\xfe 10:54 UTC\n"]
        with self.holder().lock():
            for record in forged:
                with self.subTest(record=record[:40]):
                    self.lock_file().write_bytes(record)
                    self.assertEqual(self.refused(), PLAIN, f"{MARK} an unchecked record is never shown")

    def test_the_resume_command_records_itself_while_it_holds_the_task(self):
        seen, original = [], self.consented

        def peek(cfg, args):
            seen.append(self.lock_file().read_text() if self.lock_file().exists() else "")
            return original(cfg, args)

        self.consented = peek
        self.cli("resume", "F001")
        self.assertTrue(seen, f"{MARK} the command reached the task")
        self.assertIn("resume F001", seen[0], f"{MARK} main sets the command of the lock holder")
        self.assertIn(str(os.getpid()), seen[0], f"{MARK} with its process")

    def test_registering_a_task_writes_no_lock_record(self):
        seen, original = [], self.consented

        def peek(cfg, args):
            seen.append(self.lock_file().read_text() if self.lock_file().exists() else "")
            return original(cfg, args)

        self.consented = peek
        self.cli("new", "bug", TITLE + ".")
        self.assertEqual(set(seen) | {""}, {""}, f"{MARK} new takes no task lock and writes no record")


if __name__ == "__main__":
    unittest.main()
