"""One interactive vocabulary, separate from stored data and agent evidence."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from init_support import VERRUN, calls, converse, python_repository, tools
from verrun import initialize, progress, ui, views


class Terminal(StringIO):
    def isatty(self):
        return True


class InteractiveStyleTest(unittest.TestCase):
    def test_answer_and_default_have_distinct_places(self):
        for default, expected in ((True, "Yes"), (False, "No")):
            with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
                prompts = []
                self.assertEqual(ui.ask_yes_no(lambda q: prompts.append(q) or "", "Save?", default=default), default)
                self.assertIn(progress.BOLD_YELLOW + "? Save?", prompts[0])
                self.assertIn(f"(Enter = {expected})", prompts[0])
                self.assertTrue(prompts[0].endswith("> "))

    def test_control_terminal_styles_only_the_question(self):
        with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
            q = ui.terminal_prompt("Review body\n\nRun this model? [y/N] ")
            self.assertTrue(q.startswith("Review body\n\n" + progress.BOLD_YELLOW))
            self.assertIn("(Enter = No)", q)
            self.assertNotIn("Enter =", ui.terminal_prompt("Choose a file: "))

    def test_commands_are_separate_from_comments_and_references(self):
        with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
            cmd = "verrun check"
            lines = ui.cmd_block([(cmd, "check locally")]).splitlines()
            self.assertEqual(lines[0].strip(), progress.BOLD_CYAN + cmd + progress.RESET)
            self.assertIn("# check locally", lines[1])
            self.assertEqual(ui.path("src/shop/Price.java"), "\x1b[35msrc/shop/Price.java\x1b[0m")
            self.assertNotIn(progress.BOLD_CYAN, ui.reference("\x1b[1;36mverrun setup\nNext"))
            self.assertNotIn("\n", ui.path("a\nb"))
            self.assertNotIn(progress.BOLD_CYAN, ui.command("verrun check\nverrun setup"))

    def test_control_codes_do_not_change_the_meaning_of_plain_output(self):
        for env in ({"NO_COLOR": ""}, {"CI": "true"}, {"TERM": "dumb"}):
            with redirect_stdout(Terminal()), patch.dict(os.environ, env, clear=True):
                prompts = []
                self.assertFalse(ui.ask_yes_no(lambda q: prompts.append(q) or "", "Save?"))
                text = "\n".join([*prompts, ui.path("a/b"), ui.command("verrun check"),
                                  ui.terminal_prompt("Go? [y/N] ")])
                self.assertNotIn("\x1b", text)
                self.assertIn("[y/N]", text)
                if "NO_COLOR" in env:
                    self.assertIn("Enter = No", text)

    def test_stop_commands_and_file_summaries_are_styled_without_changing_saved_text(self):
        block = [("NEXT", ["Resume"], ["verrun resume F001"], progress.BOLD_CYAN)]
        self.assertIn(progress.BOLD_CYAN + "verrun resume F001" + progress.RESET,
                      views.stop_block_text(block, colour=True))
        files = [dict(path="src/A.java", added=2, removed=1, new=False)]
        with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("\x1b", "\n".join(views.changes_text(files)))
            self.assertIn(ui.path("src/A.java"), "\n".join(views.changes_text(files, colour=True)))

    def test_init_in_a_pty_separates_readme_examples_from_actions_and_keeps_the_same_config(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            env = dict(tools(base / "bin"), TERM="xterm-256color")
            texts = []
            for mode in ("compact", "verbose"):
                readme = "# Shop\n" + "```" + "sh\nverrun check\n" + "```" + "\n"
                repo = python_repository(base / mode / "app", readme=readme, agents="# Shop\n")
                evidence = initialize.evidence(initialize.discover(repo))
                self.assertIn("verrun check", evidence)
                self.assertNotIn("\x1b", evidence)
                args = [str(VERRUN), "init"] + (["--verbose"] if mode == "verbose" else [])
                question = "Save these build checks?"
                read = [(question, "v")] if mode == "compact" else []  # verbose shows the whole file at once
                code, raw = converse(args, repo, env, [*read, (question, "y"), ("Continue to setup now?", "n")],
                                     timeout=20)
                plain = re.sub(r"\x1b\[[0-9;]*m", "", raw)
                self.assertIn("(Enter = not now)", plain)
                self.assertIn("(Enter = go to setup)", plain)
                self.assertEqual(plain.count(f"{VERRUN} setup"), 1)
                self.assertIn(progress.BOLD_CYAN + str(VERRUN) + " setup", raw)
                self.assertNotIn(progress.BOLD_CYAN + "verrun check", raw)
                if mode == "compact":
                    self.assertIn("init --verbose", plain)
                    self.assertNotIn("verrun check", plain)
                else:
                    self.assertIn("verrun check", plain)
                    self.assertIn("src/calc/__init__.py", plain)
                saved = (repo / initialize.SHARED).read_text()
                whole = "\n".join("    " + line for line in saved.splitlines())
                self.assertIn(whole, plain.rsplit(question, 1)[0])
                self.assertEqual(whole in plain.split(question)[0], mode == "verbose")
                self.assertNotIn("\x1b", saved)
                texts.append(saved)
            self.assertEqual(*texts)
            self.assertEqual(calls(base / "bin"), [])

    def test_help_highlights_sections_and_keeps_text_and_spacing(self):
        from verrun import commands
        before = commands.build_parser().format_help()
        with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
            shown = commands.build_parser().format_help()
            self.assertIn(progress.BOLD + "Everyday:" + progress.RESET, shown)
            self.assertIn(progress.BOLD + "status" + progress.RESET, shown)
            self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", shown), before)
            self.assertNotIn(progress.BOLD_CYAN + "status [ID]", shown)

    def test_list_colours_the_real_stage_not_words_from_the_task_title(self):
        entry = dict(id="F001", status="Blocked at: review", stage="BLOCKED", kind="feature",
                     title="Completed · verrun setup", priority="P2")
        before = views.list_text([entry])
        with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
            text = views.list_text([entry])
            self.assertIn(progress.BOLD_RED + "Blocked at: review", text)
            self.assertNotIn(progress.GREEN_BOLD, text)
            self.assertNotIn(progress.BOLD_CYAN, text)
            self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", text), before)

    def test_diagnostic_action_is_separate_from_its_explanation(self):
        from verrun import diagnostics
        info = dict(task_id="F001", stage="PAUSED", pipeline="fast", verification="red",
                    version="test", current_engine="local", last_call_engine=None, model_calls=0, corrections=0,
                    recent_stages=[], stop=None, last_test_gate=None, open_findings=[], pending_scope=False)
        with redirect_stdout(Terminal()), patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("\x1b", "\n".join(diagnostics.lines(info)))
            self.assertIn(progress.BOLD_CYAN + "verrun status F001" + progress.RESET,
                          "\n".join(diagnostics.lines(info, interactive=True)))
