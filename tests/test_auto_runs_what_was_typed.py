"""F067: `new --auto` starts a saved task only when the typed request is that task's request.

A typed request whose first line has the same words as a saved BACKLOG task, but another text, kind or
dependencies, starts nothing: it says which task matched, shows both first lines and how to go on.
Synthetic repository of the other suites, fake agents and gates: no model, no network and no provider CLI.
"""
import shlex
import unittest

import test_auto_run as autorun
from verrun import main as app

MARK = "[F067 regression]"
OLD = "Reject amounts < 0"
TYPED = "Reject amounts <= 0"
DIFFERS = "has the same first line but another"


class TypedRequest(autorun.Consenting):
    def setUp(self):
        super().setUp()
        self.local(autorun.BOTH)

    def task_path(self, key):
        return self.root / ".verrun/local/tasks" / key

    def one_line(self, output, start):
        lines = [line.strip() for line in output.splitlines() if line.strip().startswith(start)]
        self.assertEqual(len(lines), 1, f"{MARK} one line starting with {start!r}: {output}")
        return lines[0]

    def refused_run(self, *argv, key="F001"):
        """A --auto command that must stop before any model call, with the refusal and both first lines."""
        code, output = self.auto(*argv)
        self.assertEqual((code, self.stages(), self.refused, self.providers.seen), (app.STOPPED, [], [], []),
                         f"{MARK} nothing starts and no model is called: {output}")
        self.assertIn(f"[VERRUN] {key} {DIFFERS}", output, f"{MARK} the task with the same first line is named")
        self.assertIn("no model was called", output.lower(), f"{MARK} says that no model was called: {output}")
        self.one_line(output, "Saved:")
        self.one_line(output, "Typed:")
        self.assertIn(f"run {key} --auto", output, f"{MARK} the way to run the task as it is saved: {output}")
        self.assertIn("a new request with a different first line", output, f"{MARK} the other way on: {output}")
        self.assertNotIn("· registered", output, f"{MARK} no task is registered: {output}")
        self.assertNotIn("Automatic run ", output, f"{MARK} no automatic run is started: {output}")
        return output

    def duplicate_lines(self, output):
        return [line for line in output.splitlines() if "duplicate of existing task" in line]


class AutoRefusesAnotherTextTest(TypedRequest):
    def test_two_sentences_with_the_same_words_start_nothing_and_show_both_first_lines(self):
        self.ok("new", OLD)
        self.providers.seen.clear()
        output = self.refused_run("new", TYPED, "--auto")
        self.assertIn(f"[VERRUN] F001 {DIFFERS} text", output, f"{MARK} the text differs: {output}")
        self.assertIn(OLD, self.one_line(output, "Saved:"), f"{MARK} the saved first line: {output}")
        self.assertIn(TYPED, self.one_line(output, "Typed:"), f"{MARK} the typed first line: {output}")
        self.assertFalse(self.task_path("F002").exists(), f"{MARK} no second task")
        self.assertFalse((self.root / ".verrun/local/F002").exists(), f"{MARK} no second task state")
        self.assertEqual(self.git("for-each-ref", "refs/heads/verrun/"), "", f"{MARK} no verrun/ branch")
        lines = self.duplicate_lines(output)
        self.assertEqual(len(lines), 1, f"{MARK} one duplicate line: {output}")
        self.assertNotIn("another", lines[0], f"{MARK} the new sentences are on their own lines")
        self.assertNotIn("different first line", lines[0], f"{MARK} an open task's duplicate line stays")

    def test_the_same_first_line_with_a_rewritten_body_is_refused(self):
        self.ok("new", OLD + "\n\nOld rule.")
        self.providers.seen.clear()
        output = self.refused_run("new", OLD + "\n\nNew rule.", "--auto")
        self.assertIn(f"[VERRUN] F001 {DIFFERS} text", output, f"{MARK} the text differs: {output}")
        self.assertIn(OLD, self.one_line(output, "Saved:"), f"{MARK} the saved first line: {output}")
        self.assertIn(OLD, self.one_line(output, "Typed:"), f"{MARK} the typed first line: {output}")
        self.assertNotIn("Old rule.", output, f"{MARK} only first lines are shown")
        self.assertNotIn("New rule.", output, f"{MARK} only first lines are shown")
        self.assertFalse(self.task_path("F002").exists(), f"{MARK} no second task")

    def test_the_same_text_with_another_kind_is_refused(self):
        self.ok("new", "Keep path encoding stable")  # a feature
        self.providers.seen.clear()
        self.refused_run(*autorun.NEW)  # a bug
        self.assertFalse(self.task_path("F002").exists(), f"{MARK} no second task")

    def test_a_typed_dependency_the_saved_task_does_not_have_is_refused(self):
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("new", "bug", "Support HTTP HEAD requests")
        self.providers.seen.clear()
        saved = (self.task_path("F001") / "intake.json").read_bytes()
        self.refused_run("new", "bug", "Keep path encoding stable", "--depends-on", "F002", "--auto")
        self.assertEqual((self.task_path("F001") / "intake.json").read_bytes(), saved,
                         f"{MARK} the saved intake is unchanged")
        self.assertFalse(self.task_path("F003").exists(), f"{MARK} no new task")

    def test_a_saved_dependency_left_out_of_the_typed_request_is_refused(self):
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("new", "bug", "Support HTTP HEAD requests", "--depends-on", "F001")
        self.providers.seen.clear()
        self.refused_run("new", "bug", "Support HTTP HEAD requests", "--auto", key="F002")
        self.assertFalse(self.task_path("F003").exists(), f"{MARK} no new task")

    def test_a_typed_limit_is_kept_in_the_command_that_runs_the_saved_task(self):
        self.ok("new", OLD)
        self.providers.seen.clear()
        output = self.refused_run("new", TYPED, "--auto", "--max-calls", "4")
        lines = [line for line in output.splitlines() if "run F001 --auto" in line]
        self.assertEqual(len(lines), 1, f"{MARK} one line with the run command: {output}")
        words = shlex.split(lines[0])
        words[-1] = words[-1].rstrip(".")
        starts = [index for index in range(len(words) - 1) if words[index:index + 2] == ["run", "F001"]]
        self.assertEqual(len(starts), 1, f"{MARK} one run command: {lines[0]}")
        self.assertEqual(words[starts[0]:], ["run", "F001", "--auto", "--max-calls", "4"],
                         f"{MARK} the typed limit is kept: {lines[0]}")


class AutoRunsTheSameRequestTest(TypedRequest):
    """Behaviour that stays: a typed request that is exactly the saved one still starts it."""

    def test_exactly_the_same_text_starts_the_saved_task(self):
        self.ok("new", "bug", "Keep path encoding stable")
        code, output = self.auto(*autorun.NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True),
                         f"{MARK} the saved task starts as today: {output}")
        self.assertEqual(self.refused, [], f"{MARK} no call was refused")
        self.assertNotIn(DIFFERS, output, f"{MARK} no refusal for the same request")
        self.assertFalse(self.task_path("F002").exists(), f"{MARK} no second task")

    def test_the_same_text_with_whitespace_around_it_starts_the_saved_task(self):
        self.ok("new", "bug", "Keep path encoding stable")
        code, output = self.auto("new", "bug", " Keep path encoding stable \n", "--auto")
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True),
                         f"{MARK} whitespace around the text is no other text: {output}")
        self.assertNotIn(DIFFERS, output, f"{MARK} no refusal for the same request")


class WithoutAutoTest(TypedRequest):
    def test_without_a_terminal_today_s_output_gains_the_differs_sentence(self):
        self.ok("new", OLD)
        self.providers.seen.clear()
        code, output = self.auto("new", TYPED)
        self.assertEqual((code, self.stages(), self.providers.seen), (0, [], []),
                         f"{MARK} no error and no model call: {output}")
        lines = self.duplicate_lines(output)
        self.assertEqual(len(lines), 1, f"{MARK} today's duplicate line: {output}")
        self.assertIn("F001", lines[0], f"{MARK} the existing task")
        self.assertNotIn("different first line", lines[0], f"{MARK} an open task's duplicate line stays")
        self.assertIn(f"[VERRUN] F001 {DIFFERS} text", output, f"{MARK} the text differs: {output}")
        self.assertIn(OLD, self.one_line(output, "Saved:"), f"{MARK} the saved first line: {output}")
        self.assertIn(TYPED, self.one_line(output, "Typed:"), f"{MARK} the typed first line: {output}")
        self.assertIn("Next: ", output, f"{MARK} today's Next lines: {output}")
        self.assertNotIn("Automatic run ", output, f"{MARK} nothing starts: {output}")
        self.assertFalse(self.task_path("F002").exists(), f"{MARK} no second task")

    def test_at_a_terminal_another_text_is_not_offered(self):
        self.ok("new", OLD)
        self.providers.seen.clear()
        self.terminal, self.models["start"] = True, False
        code, output = self.auto("new", TYPED)
        self.assertIn(f"[VERRUN] F001 {DIFFERS} text", output, f"{MARK} the text differs: {output}")
        self.assertEqual((self.questions, self.model_questions), ([], []), f"{MARK} nobody is asked: {output}")
        self.assertEqual((code, self.stages()), (0, []), f"{MARK} nothing starts: {output}")
        self.assertFalse(self.task_path("F002").exists(), f"{MARK} no second task")

    def test_the_same_text_at_a_terminal_is_still_offered(self):
        self.ok("new", "bug", "Keep path encoding stable")
        self.terminal, self.models["start"] = True, False
        code, output = self.auto("new", "bug", "Keep path encoding stable")
        self.assertNotIn(DIFFERS, output, f"{MARK} no refusal for the same request: {output}")
        self.assertTrue(self.model_questions, f"{MARK} the saved task is offered as today: {output}")
        self.assertEqual(self.stages(), [], f"{MARK} the owner's no starts nothing")


if __name__ == "__main__":
    unittest.main()
