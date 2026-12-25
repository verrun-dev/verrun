"""F019: colour, a little air and a shorter echo of the typed command, only on an interactive terminal.

Every stream here is a fake: a StringIO that says it is a terminal, or one that does not. The full run uses the
fake agents and fake build checks of tests/test_auto_run.py. No model, provider CLI or network is used.
"""
import ast
import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_presentation as presentation
import test_auto_run as auto_run
from verrun import main as app
from verrun import progress
from verrun.core import State
from verrun.display import Display

CLEAR = "\r\x1b[K"
TAG = "\x1b[1;36m"
RESET = "\x1b[0m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RED = "\x1b[31m"
SGR = re.compile(r"\x1b\[([0-9;]*)m")
ALLOWED = {"0", "1", "31", "32", "33", "36"}
ELLIPSIS = "…"
VERDICTS = {"APPROVED": GREEN, "DELIVERED": GREEN, "passed": GREEN, "CHANGES_REQUIRED": YELLOW,
            "BLOCKED": RED, "UNVERIFIED": RED, "failed": RED}
TITLE = "Keep path encoding stable when a synthetic request path has many segments"
LONG_COMMAND = shlex.join(["./verrun", "new", "bug", TITLE, "--auto"])
SHORT_COMMAND = shlex.join(["./verrun", "new", "bug", TITLE[:59] + ELLIPSIS, "--auto"])
LINES = ("[VERRUN] PLANNING · x", "[REVIEW] · APPROVED", "  first failure: x", "[VERRUN] PLAN_READY · y")
PLAIN = "".join(line + "\n" for line in LINES)


def reset_progress():
    try:
        progress.style(False)
    except AttributeError:
        pass  # the switch is missing: every test that needs it fails on its own F019 assertion
    progress._state_last = False
    progress._active.clear()
    progress._drawn = None


def terminal_environment(case):
    environ = patch.dict(os.environ, {"TERM": "xterm-256color"})
    environ.start()
    case.addCleanup(environ.stop)
    os.environ.pop("NO_COLOR", None)
    # The simulated owner terminal must not inherit the build runner's CI mode.
    for name in progress.CI_VARIABLES:
        os.environ.pop(name, None)


class Screen(StringIO):
    """A fake standard output that says whether it is a terminal and records every write."""

    def __init__(self, tty=True):
        super().__init__()
        self.tty = tty
        self.writes = []

    def isatty(self):
        return self.tty

    def write(self, text):
        self.writes.append(text)
        return super().write(text)


class Switch:
    """The new progress API, named directly; a missing one fails on an assertion with its marker."""

    def switch_style(self, on):
        try:
            switch = progress.style
        except AttributeError:
            self.fail("F019-STYLE-SWITCH missing: progress.style")
        return switch(on)

    def shortened_echo(self, command):
        try:
            cut = progress.shorten
        except AttributeError:
            self.fail("F019-SHORTEN missing: progress.shorten")
        return cut(command)


class StyleCase(Switch, unittest.TestCase):
    def setUp(self):
        reset_progress()
        self.addCleanup(reset_progress)
        terminal_environment(self)

    def screen(self, tty=True, width=120):
        stream = Screen(tty)
        for patcher in (patch("sys.stdout", stream),
                        patch("shutil.get_terminal_size", return_value=os.terminal_size((width, 24)))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return stream

    def state(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        directory = Path(scratch.name) / "F001"
        directory.mkdir()
        return State(directory, {"id": "F001"})

    def codes(self, output):
        return {code for match in SGR.findall(output) for code in (match.split(";") if match else ["0"])}


class StageLineTest(StyleCase):
    def test_a_stage_line_gets_its_tag_and_one_empty_line_and_the_next_gets_none(self):
        stream = self.screen()
        state = self.state()
        self.switch_style(True)
        state.move("REFINING", "first")
        state.move("REFINED", "second")
        expected = (CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " REFINING · first\n"
                    + CLEAR + TAG + "[VERRUN]" + RESET + " REFINED · second\n")
        self.assertEqual(stream.getvalue(), expected,
                         "F019-STAGE a stage line gets a bold-cyan tag and one empty line; the next one gets none")

    def test_the_first_stage_line_after_turning_style_on_gets_the_empty_line(self):
        stream = self.screen()
        progress.say("[VERRUN] PLANNING · before")
        self.switch_style(True)
        mark = len(stream.getvalue())
        progress.say("[VERRUN] PLAN_READY · after")
        self.assertEqual(stream.getvalue()[mark:], CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " PLAN_READY · after\n",
                         "F019-STAGE the first stage line after style(True) gets its empty line")

    def test_a_line_between_two_stage_lines_brings_the_empty_line_back(self):
        stream = self.screen()
        self.switch_style(True)
        progress.say("[VERRUN] PLANNING · x")
        progress.say("[MODEL] F001 · plan")
        progress.say("[VERRUN] PLAN_READY · y")
        expected = (CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " PLANNING · x\n"
                    + CLEAR + TAG + "[MODEL]" + RESET + " F001 · plan\n"
                    + CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " PLAN_READY · y\n")
        self.assertEqual(stream.getvalue(), expected, "F019-STAGE a line that is no stage line resets the air")

    def test_an_indented_continuation_after_a_stage_line_brings_the_empty_line_back(self):
        # Regression: the air was decided by the first line of a write, so a stage line followed by an indented
        # line in the same write held back the empty line before the next stage line.
        stream = self.screen()
        self.switch_style(True)
        progress.say("[VERRUN] PLANNING · x\n  detail")
        progress.say("[VERRUN] PLAN_READY · y")
        expected = (CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " PLANNING · x\n  detail\n"
                    + CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " PLAN_READY · y\n")
        self.assertEqual(stream.getvalue(), expected,
                         "F019-STAGE-LAST the last physical line written decides the air before the next stage line")

    def test_every_leading_tag_is_bold_cyan(self):
        self.switch_style(True)
        for tag in ("[MODEL]", "[CHECK]", "[TESTER]", "[CLAUDE/planner]"):
            with self.subTest(tag=tag):
                stream = self.screen()
                progress.say(f"{tag} F001 · plan")
                self.assertEqual(stream.getvalue(), CLEAR + TAG + tag + RESET + " F001 · plan\n",
                                 f"F019-STAGE the tag {tag} is bold cyan and the rest is plain")


class VerdictTest(StyleCase):
    def test_each_verdict_word_gets_its_colour(self):
        self.switch_style(True)
        for word, colour in VERDICTS.items():
            with self.subTest(word=word):
                stream = self.screen()
                progress.say(f"[REVIEW] · {word}")
                self.assertEqual(stream.getvalue(),
                                 CLEAR + TAG + "[REVIEW]" + RESET + " · " + colour + word + RESET + "\n",
                                 f"F019-VERDICT {word} is coloured {colour!r}")

    def test_the_example_review_line(self):
        stream = self.screen()
        self.switch_style(True)
        progress.say("[REVIEW] · APPROVED")
        output = stream.getvalue()
        self.assertIn("\x1b[1;36m[REVIEW]\x1b[0m", output, "F019-VERDICT the tag is ESC[1;36m ... ESC[0m")
        self.assertIn("\x1b[32mAPPROVED\x1b[0m", output, "F019-VERDICT APPROVED is ESC[32m ... ESC[0m")

    def test_a_check_line_and_a_word_that_is_no_verdict(self):
        self.switch_style(True)
        cases = {"[CHECK] VERRUN-TESTS · passed": CLEAR + TAG + "[CHECK]" + RESET + " VERRUN-TESTS · " + GREEN
                 + "passed" + RESET + "\n",
                 "[CHECK] VERRUN-TESTS · failed": CLEAR + TAG + "[CHECK]" + RESET + " VERRUN-TESTS · " + RED
                 + "failed" + RESET + "\n",
                 "[MODEL] refine · DELIVERED · 12s": CLEAR + TAG + "[MODEL]" + RESET + " refine · " + GREEN
                 + "DELIVERED" + RESET + " · 12s\n",
                 "[MODEL] F001 · refine · APPROVED": CLEAR + TAG + "[MODEL]" + RESET
                 + " F001 · refine · APPROVED\n"}
        for text, expected in cases.items():
            with self.subTest(text=text):
                stream = self.screen()
                progress.say(text)
                self.assertEqual(stream.getvalue(), expected,
                                 "F019-VERDICT only the word right after the first ' · ' is coloured")

    def test_only_the_allowed_codes_are_used(self):
        stream = self.screen()
        self.switch_style(True)
        for text in ("[VERRUN] PLANNING · x", *(f"[REVIEW] · {word}" for word in VERDICTS), "  first failure: x"):
            progress.say(text)
        used = self.codes(stream.getvalue())
        self.assertTrue(used, "F019-VERDICT colour codes are written on a terminal")
        self.assertLessEqual(used, ALLOWED, f"F019-VERDICT only SGR 0, 1, 31, 32, 33 and 36: {sorted(used)}")


class UncolouredTest(StyleCase):
    def test_an_indented_findings_line_has_no_escape_sequence(self):
        stream = self.screen()
        self.switch_style(True)
        progress.say("  first failure: x")
        output = stream.getvalue()
        self.assertEqual(output, CLEAR + "  first failure: x\n", "F019-INDENT an indented line is never coloured")
        self.assertIsNone(SGR.search(output), "F019-INDENT no SGR sequence in an indented line")

    def test_no_live_redraw_has_a_colour_code(self):
        stream = self.screen()
        self.switch_style(True)
        with progress.track("MODEL", events=True) as shown:
            shown.event(3, "Read")
            shown.note("Alive · 5s", "[MODEL] Alive · 5s (no new tool event)")
            progress.say("[REVIEW] · APPROVED")
            progress._tick()
        # A live redraw starts with CLEAR and is never ended by a newline; every one of them is inspected.
        redraws = [write for write in stream.writes if write.startswith(CLEAR) and not write.endswith("\n")]
        self.assertTrue([write for write in redraws if "[MODEL]" in write], "F019-LIVE the live line is drawn")
        self.assertEqual([write for write in redraws if SGR.search(write)], [],
                         "F019-LIVE no live redraw is ever coloured")
        lines = [write for write in stream.writes if write.endswith("\n")]
        self.assertEqual(lines, [CLEAR + TAG + "[REVIEW]" + RESET + " · " + GREEN + "APPROVED" + RESET + "\n"],
                         "F019-LIVE the permanent line is coloured, the live line is not")


class ShortenTest(StyleCase):
    def shortened(self, command):
        self.screen()
        self.switch_style(True)
        return self.shortened_echo(command)

    def test_a_long_argument_is_cut_to_59_characters_and_an_ellipsis(self):
        self.assertEqual(self.shortened("./verrun new " + "a" * 80), "./verrun new '" + "a" * 59 + ELLIPSIS + "'",
                         "F019-SHORTEN an 80-character argument becomes 59 characters and an ellipsis")

    def test_a_quoted_argument_keeps_its_quotes(self):
        self.assertGreater(len(TITLE), 60, "F019-SHORTEN the synthetic title is longer than 60 characters")
        result = self.shortened(LONG_COMMAND)
        self.assertEqual(result, SHORT_COMMAND, "F019-SHORTEN the long title is shortened, the rest stays")
        self.assertEqual(result, "./verrun new bug '" + TITLE[:59] + ELLIPSIS + "' --auto",
                         "F019-SHORTEN the shortened argument stays inside its quotes")

    def test_sixty_characters_stay_and_sixty_one_are_cut(self):
        self.assertEqual(self.shortened("./verrun new " + "b" * 60), "./verrun new " + "b" * 60,
                         "F019-SHORTEN an argument of exactly 60 characters stays whole")
        self.assertEqual(self.shortened("./verrun new " + "b" * 61), "./verrun new '" + "b" * 59 + ELLIPSIS + "'",
                         "F019-SHORTEN an argument of 61 characters is shortened")

    def test_an_unbalanced_quote_comes_back_unchanged(self):
        command = "./verrun new 'unbalanced " + "c" * 70
        self.assertEqual(self.shortened(command), command, "F019-SHORTEN a command shlex cannot split is unchanged")

    def test_off_a_terminal_or_with_style_off_nothing_is_shortened(self):
        self.screen(tty=False)
        self.switch_style(True)
        self.assertEqual(self.shortened_echo(LONG_COMMAND), LONG_COMMAND,
                         "F019-SHORTEN a pipe keeps the full command")
        self.screen()
        self.switch_style(False)
        self.assertEqual(self.shortened_echo(LONG_COMMAND), LONG_COMMAND,
                         "F019-SHORTEN without style(True) the full command is shown")


class ClearFirstTest(StyleCase):
    def test_a_state_line_written_while_a_call_is_tracked_clears_the_live_line_first(self):
        stream = self.screen()
        state = self.state()
        with progress.track("MODEL", events=True) as shown:
            shown.event(3, "Read")
            mark = len(stream.getvalue())
            state.move("REFINING", "synthetic note")
            segment = stream.getvalue()[mark:]
        self.assertTrue(segment.startswith(CLEAR),
                        f"F019-CHECK-CLEAR the live line is cleared before the state line: {segment!r}")
        self.assertIn("[VERRUN] REFINING · synthetic note\n", segment, "F019-CHECK-CLEAR the state line is whole")

    def test_workflow_has_no_bare_print_left(self):
        tree = ast.parse((SCRIPTS / "src/verrun/workflow.py").read_text())
        prints = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Name) and node.func.id == "print"]
        self.assertEqual(prints, [], "F019-CHECK-CLEAR every workflow line goes through progress.say")


class PlainOutputTest(StyleCase):
    def sequence(self):
        for line in LINES:
            progress.say(line)
        return self.shortened_echo(LONG_COMMAND)

    def test_a_pipe_no_color_and_a_dumb_terminal_keep_todays_bytes(self):
        for case in ("pipe", "NO_COLOR", "TERM=dumb"):
            with self.subTest(case=case):
                reset_progress()
                os.environ.pop("NO_COLOR", None)
                os.environ["TERM"] = "xterm-256color"
                stream = self.screen(tty=case != "pipe")
                if case == "NO_COLOR":
                    os.environ["NO_COLOR"] = "1"
                if case == "TERM=dumb":
                    os.environ["TERM"] = "dumb"
                self.switch_style(True)
                shown = self.sequence()
                output = stream.getvalue()
                self.assertEqual(output, PLAIN, f"F019-PLAIN {case} gives today's bytes")
                self.assertNotIn("\x1b", output, f"F019-PLAIN {case} writes no escape sequence")
                self.assertNotIn("\n\n", output, f"F019-PLAIN {case} adds no empty line")
                self.assertEqual(shown, LONG_COMMAND, f"F019-PLAIN {case} keeps the full command")

    def test_without_style_a_terminal_keeps_todays_bytes(self):
        stream = self.screen()
        shown = self.sequence()
        self.assertEqual(stream.getvalue(), "".join(CLEAR + line + "\n" for line in LINES),
                         "F019-EXISTING without style(True) a terminal gets today's lines")
        self.assertEqual(shown, LONG_COMMAND, "F019-EXISTING without style(True) nothing is shortened")


class RunOutputTest(Switch, auto_run.AutoRun):
    """The real CLI on a fake terminal, with the fake agents and build checks of tests/test_auto_run.py."""

    def setUp(self):
        super().setUp()
        reset_progress()
        self.addCleanup(reset_progress)
        terminal_environment(self)

    def tty_cli(self, *argv):
        quiet = Display(None, env={}, tty=False)  # no optional rendering tool is started
        made = []

        def screen():
            made.append(Screen())
            return made[-1]

        with patch.object(presentation, "StringIO", screen):
            code, output = self.cli(*argv, screen=quiet)
        self.out = next(stream for stream in made if stream is not self.err)
        return code, output

    def test_a_long_typed_command_is_shortened_on_the_terminal_and_stored_whole(self):
        code, output = self.tty_cli("new", "bug", TITLE, "--auto")
        output += self.err.getvalue()
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertIn(f"[VERRUN] Automatic run · {SHORT_COMMAND}", output,
                      "F019-ACTOR the echo of the typed command is shortened")
        self.assertIn(f"Automatically, by {SHORT_COMMAND}", output, "F019-ACTOR the approval echo is shortened")
        self.assertNotIn(f"Automatic run · {LONG_COMMAND}", output, "F019-ACTOR the full command is not echoed")
        self.assertNotIn(f"Automatically, by {LONG_COMMAND}", output, "F019-ACTOR the full command is not echoed")
        self.assertIn(TAG + "[VERRUN]" + RESET + " REFINING · ", output, "F019-ACTOR a stage line of the run is coloured")
        actors = self.actors()
        self.assertIn("final", actors, "F019-ACTOR the final approval was stored")
        self.assertEqual(set(actors.values()), {f"automatic · {LONG_COMMAND}"},
                         "F019-ACTOR the stored actor keeps the full command")
        message = self.git("log", "-1", "--format=%B", "verrun/F001")
        self.assertIn(f"Final approval by an automatic run ({SHORT_COMMAND}): ", " ".join(message.split()),
                      "F056 the commit message shows the shortened command")
        self.assertFalse(self.switch_style(False), "F019-ACTOR main turns colour and air off when the run ends")

    def test_the_runs_check_line_clears_the_live_line_while_a_call_is_tracked(self):
        tracked = contextlib.ExitStack()
        self.addCleanup(tracked.close)
        active_at_check = []

        def tracking(check):
            def checked(*args):
                records = check(*args)
                tracked.enter_context(progress.track("MODEL", events=True))  # a call still runs when the gates report
                return records
            return checked

        # A bug task runs RED before GREEN, so both checks report while a call is tracked.
        self.gates.red, self.gates.green = tracking(self.gates.red), tracking(self.gates.green)
        say = progress.say

        def closing(text):
            if text.startswith("[CHECK]"):
                active_at_check.append(bool(progress._active))
            say(text)
            if text.startswith("[CHECK]"):
                tracked.close()

        with patch.object(progress, "say", closing):
            code, output = self.tty_cli("new", "bug", TITLE, "--auto")
        self.assertEqual(code, 0, output + self.err.getvalue())
        self.assertTrue(active_at_check, "F019-CHECK-CLEAR the workflow writes its [CHECK] line through progress.say")
        self.assertTrue(active_at_check[0], "F019-CHECK-CLEAR the first [CHECK] line is written while a call is tracked")
        checks = [write for write in self.out.writes if "[CHECK]" in write]
        self.assertTrue(checks, "F019-CHECK-CLEAR the run writes a [CHECK] line")
        self.assertEqual([write for write in checks if not write.startswith(CLEAR)], [],
                         "F019-CHECK-CLEAR the actual gate line begins with the clear sequence")

    def test_a_piped_run_keeps_the_full_echo_and_no_escape(self):
        code, output = self.auto("new", "bug", TITLE, "--auto")
        self.assertEqual(code, 0, output)
        self.assertIn(f"[VERRUN] Automatic run · {LONG_COMMAND}", output, "F019-PLAIN a pipe echoes the full command")
        self.assertNotIn("\x1b", output, "F019-PLAIN a piped run writes no escape sequence")

    def test_json_on_a_terminal_writes_exactly_the_bytes_of_a_pipe(self):
        self.registered()
        code, piped = self.cli("status", "F001", "--json")
        self.assertEqual(code, 0, piped + self.err.getvalue())
        code, shown = self.tty_cli("status", "F001", "--json")
        self.assertEqual(code, 0, shown + self.err.getvalue())
        # The time fields count up between the two calls; every other byte must be the same.
        timeless = lambda text: re.sub(r'("\w*seconds\w*": )[\d.]+', r"\1N", text)
        self.assertEqual(timeless(shown), timeless(piped),
                         "F019-PLAIN --json on a terminal writes exactly the bytes of a pipe")
        self.assertNotIn("\x1b", shown, "F019-PLAIN --json writes no escape sequence at all")
        self.assertNotIn("\x1b", "".join(self.out.writes), "F019-PLAIN no write of --json holds an escape sequence")
        self.assertIn("tasks", json.loads(shown), "F019-PLAIN the JSON document is unchanged")

    def test_json_turns_style_off_for_lines_written_during_the_command(self):
        self.registered()
        original, shown = app.emit, []

        def emit(value):
            for line in LINES:
                progress.say(line)
            shown.append(progress.shorten(LONG_COMMAND))
            original(value)

        with patch.object(app, "emit", emit):
            code, output = self.tty_cli("status", "F001", "--json")
        self.assertEqual(code, 0, output + self.err.getvalue())
        expected = "".join(CLEAR + line + "\n" for line in LINES)
        self.assertEqual(output[:len(expected)], expected, f"F019-PLAIN --json gives today's bytes: {output[:300]!r}")
        self.assertNotIn("\x1b", output[len(expected):], "F019-PLAIN --json writes no escape after those lines")
        self.assertEqual(shown, [LONG_COMMAND], "F019-PLAIN --json keeps the full command")
        self.assertIn("tasks", json.loads(output[len(expected):]), "F019-PLAIN the JSON document is unchanged")


if __name__ == "__main__":
    unittest.main()
