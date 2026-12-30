"""At a terminal, verrun new and verrun refine check the project before the first model call without --check.

The real CLI runs with fake agents, and verrun check itself is replaced by a fake that counts its runs: no build tool
is started. A terminal is faked by giving standard input and the captured standard output a file descriptor that a
replaced os.isatty calls a terminal. What is proved: both streams must be a terminal, --no-check still wins and is
remembered, a trusted record and a documentation task run nothing, and a failure stops as --check stops.
"""
import argparse
from io import StringIO
import unittest
from unittest.mock import patch

import test_check_before_first_call as before
from verrun import main as app
from verrun.cli import cli

DEFAULT = "[CHECK] Checking the project before the first model call. --no-check skips it."
PASSED = "[CHECK] Project checks pass on the source"
REFINER = "[MODEL] F001 · refine · refiner"
STDIN_FD = 900
STDOUT_FD = 901


class FakeStdin:
    """Standard input with a file descriptor of its own, that says it is no terminal when asked directly."""
    def fileno(self):
        return STDIN_FD

    def isatty(self):
        return False

    def read(self, *args):
        return ""

    def readline(self, *args):
        return ""


class TerminalStringIO(StringIO):
    """The captured output, with a file descriptor that only the replaced os.isatty calls a terminal."""
    def fileno(self):
        return STDOUT_FD

    def isatty(self):
        return False


def descriptors(stdin, stdout):
    return {fd for fd, on in ((STDIN_FD, stdin), (STDOUT_FD, stdout)) if on}


class ByDefault(before.Gate):
    def at(self, outcome, *argv, stdin=True, stdout=True, auto=True):
        terminal_fds = descriptors(stdin, stdout)
        self.terminal = stdin and stdout
        with patch("sys.stdin", FakeStdin()), patch("test_presentation.StringIO", TerminalStringIO), \
                patch("os.isatty", side_effect=lambda fd: fd in terminal_fds):
            return self.invoked(outcome, *argv, auto=auto)

    def new_at(self, outcome, *flags, **streams):
        return self.at(outcome, *before.NEW, "--auto", *flags, **streams)


class BothStreamsTest(ByDefault):
    def test_both_streams_a_terminal_run_the_check_once_and_say_it_runs_by_default(self):
        code, output = self.new_at(before.found(True))
        self.assertEqual(self.runs, [1], "[F082 regression] a terminal on both streams checks once\n" + output)
        self.assertEqual(output.count(DEFAULT), 1, "[F082 regression] the default line once\n" + output)
        self.assertIn(PASSED, output, "[F082 regression] the check result is shown\n" + output)
        self.assertLess(output.index(DEFAULT), output.index(PASSED),
                        "[F082 regression] the default line comes before the result\n" + output)
        self.assertIn(REFINER, output, output)
        self.assertLess(output.index(DEFAULT), output.index(REFINER),
                        "[F082 regression] the default line comes before the refiner\n" + output)

    def test_a_failed_check_at_a_terminal_stops_before_the_refiner_with_the_check_message(self):
        code, output = self.new_at(before.found(False))
        self.assertEqual((code, self.stages(), self.runs), (app.STOPPED, [], [1]),
                         "[F082 regression] a failed check at a terminal stops before the refiner\n" + output)
        self.assertEqual((self.state()["stage"], self.refined()), ("BACKLOG", False),
                         "[F082 regression] registered, not refined")
        self.assertIn("MAVEN  FAILED · exit 1", output, "[F082 regression] the failure is shown\n" + output)
        self.assertIn(before.BLOCKED, output, "[F082 regression] the BLOCKED message of --check\n" + output)
        self.assertIn(DEFAULT, output, "[F082 regression] the default line is shown\n" + output)
        self.assertLess(output.index(DEFAULT), output.index(before.BLOCKED),
                        "[F082 regression] the default line comes before BLOCKED\n" + output)
        self.assertIn(f"To work on the failure itself: {cli()} refine F001 --no-check", output,
                      "[F082 regression] the --no-check hint\n" + output)
        self.assertEqual((self.questions, self.model_questions), ([], []),
                         "[F082 regression] nobody was asked and no call was shown")


class OneStreamTest(ByDefault):
    def test_only_stdout_a_terminal_runs_no_check(self):
        code, output = self.new_at(before.found(False), stdin=False, stdout=True)
        self.assertEqual(self.runs, [], output)
        self.assertNotIn(DEFAULT, output)

    def test_only_stdin_a_terminal_runs_no_check(self):
        code, output = self.new_at(before.found(False), stdin=True, stdout=False)
        self.assertEqual(self.runs, [], output)
        self.assertNotIn(DEFAULT, output)


class NoCheckAtATerminalTest(ByDefault):
    def test_no_check_at_a_terminal_runs_none_says_so_and_is_remembered(self):
        code, output = self.new_at(before.found(False), "--no-check")
        self.assertEqual(self.runs, [], output)
        self.assertIn("[CHECK] Skipped: --no-check", output)
        self.assertNotIn(DEFAULT, output)
        self.assertIs(self.state().get("no_check"), True)

    def test_the_saved_no_check_flag_wins_at_a_terminal_without_any_flag(self):
        self.new_task(before.found(False), "--no-check")
        self.runs.clear()
        flow = self.flow()
        terminal_fds = descriptors(True, True)
        out = TerminalStringIO()
        with patch("verrun.precheck.check.run", side_effect=self.fake_run(before.found(False))), \
                patch("verrun.precheck.readiness.read", return_value=self.stored), \
                patch("sys.stdin", FakeStdin()), patch("sys.stdout", out), \
                patch("os.isatty", side_effect=lambda fd: fd in terminal_fds):
            go = app.before_first_call(flow, self.root, flow.cfg, self.root / ".verrun/local",
                                       argparse.Namespace(check=False, no_check=False))
        self.assertTrue(go, out.getvalue())
        self.assertEqual(self.runs, [], out.getvalue())
        self.assertNotIn(DEFAULT, out.getvalue())


class NothingToCheckTest(ByDefault):
    def test_a_verified_hit_at_a_terminal_reports_reuse_without_announcing_a_build(self):
        self.stored = ("current", {"passed": True, "precheck": "synthetic"})
        with patch.object(before.precheck.precheck_cache, "restored", return_value=True) as restored:
            code, output = self.new_at(before.found(False))
        restored.assert_called_once()
        self.assertEqual(self.runs, [], output)
        self.assertIn("[CHECK] Baseline cache hit", output)
        self.assertNotIn(DEFAULT, output)
        self.assertNotIn("[CHECK] Project checks", output)

    def test_a_documentation_task_at_a_terminal_runs_none(self):
        code, output = self.at(before.found(False), "new", "docs", "Explain the paths", "--auto")
        self.assertEqual(self.runs, [], output)
        self.assertNotIn(DEFAULT, output)


if __name__ == "__main__":
    unittest.main()
