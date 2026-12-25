"""F022: the remaining run lines get their colours on an interactive terminal, and the RED exit line says why it fails.

Every stream here is a fake from tests/test_terminal_style.py. The build checks are a fake run_process with a fixed
duration, and the full run uses the fake agents and fake build checks of tests/test_auto_run.py. No model, provider
CLI or network is used.
"""
import ast
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_terminal_style as style
import test_auto_run as auto_run
from verrun import main as app
from verrun import onboarding, progress
from verrun.quality import Quality

CLEAR, TAG, RESET = style.CLEAR, style.TAG, style.RESET
GREEN, YELLOW, RED = style.GREEN, style.YELLOW, style.RED
SGR, ALLOWED = style.SGR, style.ALLOWED
BOLD = "\x1b[1m"
BOLD_GREEN = "\x1b[1;32m"
MARK = "[F022 regression]"
RED_ENDING = " · the new tests must fail here"
STAGES = {"BLOCKED": RED, "FAILED": RED, "CANCELLED": RED, "COMPLETED": GREEN,
          "PAUSED": YELLOW, "CHANGES_REQUIRED": YELLOW, "PLAN_APPROVAL_REQUIRED": YELLOW,
          "FINAL_APPROVAL_REQUIRED": YELLOW}
FINISHED = ("\n[VERRUN] Automatic run finished: F001 is committed as 0123456789 on verrun/F001. "
            "Nothing was merged or pushed: read it, then merge it yourself.")
STOPPED = ("\n[VERRUN] Automatic run stopped for you at F001. See Next above.",
           "\n[VERRUN] Automatic run stopped before this approval: synthetic reason. Nothing was approved.",
           "\n[VERRUN] Automatic run stopped: the refinement says unclear, so a person decides.")
HEADINGS = ("Scope approval · F001 · Synthetic title", "Plan approval · F001 · Synthetic title",
            "Final approval · F001 · Synthetic title")
DETAILS = "\n  Why          Synthetic reason.\n  You approve  Synthetic subject.\n               second line"
APPROVED = "\nApproved: scope for F001 at 10:00. Automatically, by ./verrun new bug x --auto"
NOT_APPROVED = "\nNot approved. Nothing was changed."
RED_REPORT = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
              "<testsuite name=\"tests.test_synthetic\" tests=\"2\" failures=\"1\" errors=\"0\" skipped=\"0\">\n"
              "  <testcase name=\"test_kept\" classname=\"tests.test_synthetic\"/>\n"
              "  <testcase name=\"test_new\" classname=\"tests.test_synthetic\">\n"
              "    <failure message=\"[F001 regression] synthetic\" type=\"AssertionError\">synthetic</failure>\n"
              "  </testcase>\n"
              "</testsuite>\n")
RED_TASK = {"red_suite": "tests.test_synthetic", "test_files": ["tests/test_synthetic.py"],
            "red_marker": "[F001 regression]"}
RED_CFG = {"quality": {"red": {"argv": ["true"], "reports": "reports/*.xml"}, "build_directories": ["reports"]},
           "verrun": {"timeout_seconds": 30, "heartbeat_seconds": 30}}


def leading(node):
    """The literal text a print argument starts with, or None when it does not start with literal text."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
        return node.values[0].value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return leading(node.left)
    return None


def stdout_prints(tree):
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "print" and not any(word.arg == "file" for word in node.keywords)]


def tagged_prints(name, allowed=()):
    path = SCRIPTS / "src/verrun" / name
    found = []
    for node in stdout_prints(ast.parse(path.read_text())):
        text = leading(node.args[0]) if node.args else None
        if text is None or not text.lstrip("\n").startswith("["):
            continue
        if any(part in ast.unparse(node) for part in allowed):
            continue
        found.append(f"{name}:{node.lineno}")
    return found


def function(name, path):
    tree = ast.parse((SCRIPTS / "src/verrun" / path).read_text())
    return next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)


class ColourCase(style.StyleCase):
    def said(self, text):
        stream = self.screen()
        progress._state_last = False
        progress.say(text)
        return stream.getvalue()

    def plain_cases(self):
        for case in ("pipe", "NO_COLOR", "TERM=dumb"):
            style.reset_progress()
            os.environ.pop("NO_COLOR", None)
            os.environ["TERM"] = "xterm-256color"
            stream = self.screen(tty=case != "pipe")
            if case == "NO_COLOR":
                os.environ["NO_COLOR"] = "1"
            if case == "TERM=dumb":
                os.environ["TERM"] = "dumb"
            self.switch_style(True)
            yield case, stream

    def scratch(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name)


class ExitLineTest(ColourCase):
    """A build check that is not RED: Exit 0 is green and any other code is red."""

    def exit_line(self, code, name="VERRUN-TESTS"):
        folder = self.scratch()
        evidence = folder / "evidence"
        evidence.mkdir()
        cfg = {"quality": {}, "verrun": {"timeout_seconds": 30, "heartbeat_seconds": 30}}

        def fake(*args, **kwargs):
            return SimpleNamespace(code=code, stdout="", stderr="", duration=2.1)

        with patch("verrun.quality.run_process", fake):
            Quality(cfg).process(["true"], folder, evidence, name)

    def tracked_exit_line(self, code):
        stream = self.screen()
        self.switch_style(True)
        with progress.track("CHECK") as shown:
            shown.note("5s · building", "[CHECK] 5s · building")
            mark = len(stream.getvalue())
            self.exit_line(code)
            return stream.getvalue()[mark:]

    def test_the_exit_line_clears_the_live_line_first_and_gets_its_colour(self):
        for code, colour in ((0, GREEN), (1, RED), (-9, RED)):
            with self.subTest(code=code):
                style.reset_progress()
                segment = self.tracked_exit_line(code)
                self.assertTrue(segment.startswith(CLEAR),
                                f"{MARK} the live line is cleared before the exit line: {segment!r}")
                self.assertIn(TAG + "[VERRUN-TESTS]" + RESET + " " + colour + f"Exit {code}" + RESET + " · 2.1s\n",
                              segment, f"{MARK} Exit {code} is coloured {colour!r}: {segment!r}")

    def test_a_green_exit_line_off_a_terminal_keeps_todays_bytes(self):
        for case, stream in self.plain_cases():
            with self.subTest(case=case):
                self.exit_line(0)
                self.exit_line(1)
                self.assertEqual(stream.getvalue(), "[VERRUN-TESTS] Exit 0 · 2.1s\n[VERRUN-TESTS] Exit 1 · 2.1s\n",
                                 f"{MARK} {case} keeps today's bytes for a build check")


class RedExitLineTest(ColourCase):
    """Quality.red itself, with a synthetic rule, task and report: the RED check tells itself apart."""

    def red_check(self):
        folder = self.scratch()
        workspace, evidence = folder / "workspace", folder / "evidence"
        workspace.mkdir()
        evidence.mkdir()

        def fake(argv, cwd, *args, **kwargs):
            (Path(cwd) / "reports").mkdir(exist_ok=True)
            (Path(cwd) / "reports/TEST-synthetic.xml").write_text(RED_REPORT)
            return SimpleNamespace(code=1, stdout="", stderr="", duration=2.1)

        with patch("verrun.quality.run_process", fake):
            return Quality(RED_CFG).red(dict(RED_TASK), workspace, evidence)

    def test_the_red_exit_line_on_a_terminal_has_the_new_ending_and_no_colour_on_its_code(self):
        stream = self.screen()
        self.switch_style(True)
        with progress.track("CHECK") as shown:
            shown.note("5s · building", "[CHECK] 5s · building")
            mark = len(stream.getvalue())
            records = self.red_check()
            segment = stream.getvalue()[mark:]
        self.assertEqual(records[0]["gate"], "TEST-RED", f"{MARK} the synthetic RED check ran: {records!r}")
        self.assertTrue(segment.startswith(CLEAR), f"{MARK} the RED exit line clears the live line: {segment!r}")
        self.assertIn(TAG + "[TEST-RED]" + RESET + " Exit 1 · 2.1s" + RED_ENDING + "\n", segment,
                      f"{MARK} Quality.red writes the new ending and leaves its code plain: {segment!r}")
        self.assertLessEqual(self.codes(segment), {"0", "1", "36"},
                             f"{MARK} the RED exit code gets no green or red: {segment!r}")

    def test_the_red_exit_line_off_a_terminal_ends_with_the_new_ending(self):
        for case, stream in self.plain_cases():
            with self.subTest(case=case):
                self.red_check()
                self.assertEqual(stream.getvalue(), "[TEST-RED] Exit 1 · 2.1s" + RED_ENDING + "\n",
                                 f"{MARK} {case}: Quality.red writes the RED exit line with the new ending, no escape")


class StageColourTest(ColourCase):
    def test_each_listed_stage_gets_its_colour(self):
        self.switch_style(True)
        for stage, colour in STAGES.items():
            with self.subTest(stage=stage):
                output = self.said(f"[VERRUN] {stage} · n")
                self.assertEqual(output, CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " " + colour + stage + RESET
                                 + " · n\n", f"{MARK} {stage} is coloured {colour!r} exactly once: {output!r}")

    def test_planning_and_the_typed_echo_stay_plain(self):
        self.switch_style(True)
        self.assertEqual(self.said("[VERRUN] PLANNING · n"), CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " PLANNING · n\n",
                         f"{MARK} PLANNING gets no stage colour")
        self.assertEqual(self.said("[VERRUN] Automatic run · ./verrun new x"),
                         CLEAR + TAG + "[VERRUN]" + RESET + " Automatic run · ./verrun new x\n",
                         f"{MARK} the echo of the typed command stays plain after its tag")

    def test_automatic_run_finished_is_green_and_stopped_is_red(self):
        self.switch_style(True)
        for text, colour, words in ((FINISHED, GREEN, "Automatic run finished"),
                                    *((line, RED, "Automatic run stopped") for line in STOPPED)):
            for shown in (text, text.lstrip("\n")):
                with self.subTest(text=shown):
                    output = self.said(shown)
                    self.assertRegex(output, re.escape(colour) + " ?" + words + re.escape(RESET),
                                     f"{MARK} '{words}' is coloured {colour!r}: {output!r}")
                    self.assertIn(TAG + "[VERRUN]" + RESET, output, f"{MARK} the tag stays bold cyan: {output!r}")
                    self.assertEqual(SGR.sub("", output), CLEAR + shown + "\n",
                                     f"{MARK} only colour codes are added: {output!r}")

    def test_a_leading_empty_line_is_kept_and_the_first_tag_line_is_styled(self):
        self.switch_style(True)
        output = self.said("\n[VERRUN] COMPLETED · x")
        self.assertEqual(output, CLEAR + "\n" + TAG + "[VERRUN]" + RESET + " " + GREEN + "COMPLETED" + RESET + " · x\n",
                         f"{MARK} the empty line is kept and the state line after it is styled: {output!r}")
        output = self.said("\n[MODEL] F001 · plan\n  detail")
        self.assertEqual(output, CLEAR + "\n" + TAG + "[MODEL]" + RESET + " F001 · plan\n  detail\n",
                         f"{MARK} the first [tag] line after an empty line gets its tag colour: {output!r}")

    def test_only_the_allowed_codes_are_used(self):
        self.switch_style(True)
        output = "".join(self.said(f"[VERRUN] {stage} · n") for stage in STAGES)
        output += self.said(FINISHED) + "".join(self.said(line) for line in STOPPED)
        self.assertLessEqual(self.codes(output), ALLOWED, f"{MARK} only SGR 0, 1, 31, 32, 33 and 36: {output!r}")


class ApprovalColourTest(ColourCase):
    def test_each_approval_heading_is_bold_and_its_details_are_plain(self):
        self.switch_style(True)
        for heading in HEADINGS:
            with self.subTest(heading=heading):
                output = self.said("\n" + heading + DETAILS)
                lines = output.split("\n")
                self.assertEqual(lines[0], CLEAR, f"{MARK} the leading empty line is kept: {output!r}")
                self.assertTrue(lines[1].startswith(BOLD), f"{MARK} the heading is bold: {lines[1]!r}")
                self.assertEqual(SGR.sub("", lines[1]), heading, f"{MARK} the heading text is unchanged")
                self.assertLessEqual(self.codes(lines[1]), {"0", "1"}, f"{MARK} the heading is only bold")
                self.assertEqual("\n".join(lines[2:]), DETAILS.lstrip("\n") + "\n",
                                 f"{MARK} the indented lines stay plain: {output!r}")
                self.assertNotIn("\x1b", "\n".join(lines[2:]), f"{MARK} no escape in the indented lines")

    def test_approved_is_bold_green_and_not_approved_is_red(self):
        self.switch_style(True)
        output = self.said(APPROVED)
        self.assertEqual(output, CLEAR + "\n" + BOLD_GREEN + "Approved:" + RESET
                         + " scope for F001 at 10:00. Automatically, by ./verrun new bug x --auto\n",
                         f"{MARK} 'Approved:' is bold green and the rest is plain: {output!r}")
        output = self.said(NOT_APPROVED)
        self.assertEqual(output, CLEAR + "\n" + RED + "Not approved." + RESET + " Nothing was changed.\n",
                         f"{MARK} 'Not approved.' is red and the rest is plain: {output!r}")

    def test_approval_lines_off_a_terminal_keep_todays_bytes(self):
        texts = ("\n" + HEADINGS[0] + DETAILS, APPROVED, NOT_APPROVED, FINISHED, *STOPPED, "[VERRUN] COMPLETED · x")
        for case, stream in self.plain_cases():
            with self.subTest(case=case):
                for text in texts:
                    progress.say(text)
                output = stream.getvalue()
                self.assertEqual(output, "".join(text + "\n" for text in texts), f"{MARK} {case} gives today's bytes")
                self.assertNotIn("\x1b", output, f"{MARK} {case} writes no escape sequence")


class RoutingTest(unittest.TestCase):
    def test_guarded_modules_route_their_tagged_lines_through_say(self):
        for name in ("quality.py", "rules.py", "onboarding.py"):
            with self.subTest(name=name):
                self.assertEqual(tagged_prints(name), [],
                                 f"{MARK} every tagged stdout line of {name} goes through progress.say")

    def test_show_models_writes_its_headings_and_rows_through_say(self):
        lines = [node.lineno for node in stdout_prints(function("show_models", "onboarding.py"))]
        self.assertEqual(lines, [], f"{MARK} the Models and Pipelines blocks and the provider lines go through say")

    def test_main_routes_its_tagged_lines_through_say_except_the_typed_echo(self):
        self.assertEqual(tagged_prints("main.py", allowed=("progress.shorten(typed)",)), [],
                         f"{MARK} every tagged stdout line of main.py but the typed echo goes through progress.say")

    def test_approval_boundary_writes_its_lines_through_say(self):
        lines = [node.lineno for node in stdout_prints(function("approval_boundary", "main.py")) if node.args]
        self.assertEqual(lines, [], f"{MARK} the approval block and its outcome lines go through progress.say")


class ColouredRunTest(style.Switch, auto_run.AutoRun):
    """The real CLI on a fake terminal, with the fake agents and build checks of tests/test_auto_run.py."""

    tty_cli = style.RunOutputTest.tty_cli

    def setUp(self):
        super().setUp()
        style.reset_progress()
        self.addCleanup(style.reset_progress)
        style.terminal_environment(self)

    def test_an_automatic_run_colours_its_stage_approval_and_outcome_lines(self):
        code, output = self.tty_cli("new", "bug", style.TITLE, "--auto")
        errors = self.err.getvalue()
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), f"{MARK} the run completes: {output}{errors}")
        self.assertIn(TAG + "[VERRUN]" + RESET + " " + GREEN + "COMPLETED" + RESET + " · ", output,
                      f"{MARK} the COMPLETED state line is green")
        self.assertRegex(output, re.escape(GREEN) + " ?Automatic run finished" + re.escape(RESET),
                         f"{MARK} 'Automatic run finished' is green")
        self.assertIn(BOLD + "Scope approval · F001", output, f"{MARK} the scope approval heading is bold")
        self.assertIn(BOLD_GREEN + "Approved:" + RESET + " ", output, f"{MARK} 'Approved:' is bold green")
        self.assertIn(f"[VERRUN] Automatic run · {style.SHORT_COMMAND}", output,
                      f"{MARK} the echo of the typed command stays plain")
        self.assertNotRegex(SGR.sub("", output), r"\[(?:0|1|3[1356])m",
                            "approval summaries must not expose stripped colour codes")
        for name in (auto_run.legacy.PROD_PATH, auto_run.legacy.TEST_PATH):
            styled = "\x1b[35m" + name + RESET
            self.assertIn(styled, output, f"{MARK} the file reference is magenta")
            output = output.replace(styled, name)
        self.assertLessEqual(style.StyleCase.codes(self, output), ALLOWED,
                             f"{MARK} only SGR 0, 1, 31, 32, 33 and 36 outside file references")
        self.assertIsNone(SGR.search(errors), f"{MARK} a line written to stderr has no escape sequence: {errors!r}")

    def test_the_no_plan_stage_error_on_stderr_has_no_escape_sequence(self):
        self.registered()
        self.ok("approve", "F001")
        code, output = self.tty_cli("plan", "F001")
        errors = self.err.getvalue()
        self.assertEqual(code, 1, f"{MARK} a plan command on a fast task is refused: {output}{errors}")
        self.assertIn("[VERRUN] Pipeline fast has no plan stage. Use: ", errors,
                      f"{MARK} the no-plan-stage diagnostic is written to stderr: {errors!r}")
        self.assertIn("run F001", errors, f"{MARK} the diagnostic says what to run instead: {errors!r}")
        self.assertNotIn("\x1b", errors, f"{MARK} the no-plan-stage diagnostic has no escape byte: {errors!r}")

    def test_the_refused_recheck_on_stderr_has_no_escape_sequence(self):
        self.registered()
        code, output = self.tty_cli("resume", "F001", "--recheck")
        errors = self.err.getvalue()
        self.assertEqual(code, 1, f"{MARK} a recheck that does not apply is refused: {output}{errors}")
        self.assertIn("[VERRUN] --recheck only applies to a task that waits for a correction after failed build checks",
                      errors, f"{MARK} the refused-recheck diagnostic is written to stderr: {errors!r}")
        self.assertNotIn("\x1b", errors, f"{MARK} the refused-recheck diagnostic has no escape byte: {errors!r}")

    def test_json_keeps_the_new_lines_plain(self):
        self.registered()
        original = app.emit
        texts = ("[VERRUN] COMPLETED · x", "[VERRUN] FAILED · y", NOT_APPROVED, APPROVED, FINISHED)

        def emit(value):
            for text in texts:
                progress.say(text)
            original(value)

        with patch.object(app, "emit", emit):
            code, output = self.tty_cli("status", "F001", "--json")
        self.assertEqual(code, 0, f"{MARK} status --json succeeds: {output}{self.err.getvalue()}")
        expected = "".join(CLEAR + text + "\n" for text in texts)
        self.assertEqual(output[:len(expected)], expected, f"{MARK} --json gives today's bytes: {output[:300]!r}")
        self.assertIsNone(SGR.search(output), f"{MARK} --json writes no colour code")


class ModelsOutputTest(style.Switch, auto_run.AutoRun):
    """./verrun models: both headings are styled on a terminal, and a pipe keeps today's bytes."""

    tty_cli = style.RunOutputTest.tty_cli

    def setUp(self):
        super().setUp()
        style.reset_progress()
        self.addCleanup(style.reset_progress)
        style.terminal_environment(self)

    def models_output(self, tty):
        """The output of the models command and today's text for the configuration main gave it."""
        original, seen = app.show_models, []

        def recorded(root, cfg, args):
            seen.append(cfg)
            return original(root, cfg, args)

        with patch.object(app, "show_models", recorded):
            code, output = self.tty_cli("models") if tty else self.cli("models")
        self.assertEqual((code, len(seen)), (0, 1), f"{MARK} models runs once: {output}{self.err.getvalue()}")
        cfg = seen[0]
        return output, "\n".join(onboarding.models_text(cfg, sorted(cfg["pipelines"]))) + "\n"

    def test_both_headings_are_styled_on_a_terminal_and_the_rows_stay_plain(self):
        output, expected = self.models_output(tty=True)
        self.assertIn(TAG + "[VERRUN]" + RESET + " Models · who runs each role.", output,
                      f"{MARK} the Models heading gets its bold-cyan tag: {output!r}")
        self.assertIn(TAG + "[VERRUN]" + RESET + " Pipelines · the steps a task goes through.", output,
                      f"{MARK} the Pipelines heading gets its bold-cyan tag: {output!r}")
        rows = [line for line in output.split("\n") if line.replace(CLEAR, "").startswith("  ")]
        self.assertTrue(rows, f"{MARK} the indented rows are shown: {output!r}")
        self.assertEqual([row for row in rows if "\x1b" in row], [], f"{MARK} the indented rows stay plain")
        self.assertIn(expected, SGR.sub("", output).replace(CLEAR, ""),
                      f"{MARK} only colour codes and clears are added to the models text: {output!r}")
        self.assertLessEqual(style.StyleCase.codes(self, output), ALLOWED, f"{MARK} only the allowed SGR codes")

    def test_a_pipe_keeps_todays_bytes_for_both_blocks(self):
        output, expected = self.models_output(tty=False)
        self.assertNotIn("\x1b", output, f"{MARK} a piped models output has no escape sequence")
        self.assertIn(expected, output, f"{MARK} a pipe writes exactly today's models text: {output!r}")
        self.assertEqual(output.count("[VERRUN] Models · "), 1, f"{MARK} the Models block is written once")
        self.assertEqual(output.count("[VERRUN] Pipelines · "), 1, f"{MARK} the Pipelines block is written once")


if __name__ == "__main__":
    unittest.main()
