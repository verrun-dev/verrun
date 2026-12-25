"""Interactive layout is separate from raw commands and machine-readable output."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import commands, init_display, progress, terminal_blocks, ui


class Terminal(StringIO):
    def isatty(self):
        return True


class Blocks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"TERM": "xterm", "COLUMNS": "112"}, clear=True))
        self.stream = self.enterContext(redirect_stdout(Terminal()))

    def test_width_uses_cells_and_preserves_the_actual_command(self):
        text = ui.panel(ui.heading("名 e\u0301") + "\nDone", "Files")
        self.assertIn("╭─ Files", text)
        self.assertEqual({terminal_blocks.columns(x) for x in text.splitlines()}, {110})
        command = "verrun resume F001 " + "--long " * 30
        self.assertIn("\n" + command + "\n", ui.panel(command))
        self.assertIn("\nverrun setup\n", ui.panel("verrun setup", rules_only=True))
        self.assertEqual(terminal_blocks.frame(command, 20), command)

    def test_plain_consumers_and_no_colour(self):
        with redirect_stdout(StringIO()):
            self.assertEqual(ui.panel("data"), "data")
        for env in ({"TERM": "dumb"}, {"CI": "true"}):
            with patch.dict(os.environ, env):
                self.assertEqual(ui.panel("data"), "data")
        with patch.dict(os.environ, NO_COLOR="1"):
            self.assertNotIn("\x1b", ui.panel(ui.heading("Hello")))
            self.assertNotIn("\x1b", ui.next_steps(["verrun setup"]))

    def test_progress_is_framed_only_when_rendered_and_never_accepts_control_sequences(self):
        self.addCleanup(progress.style, progress.style(True))
        progress.say_panel("[F001] Work\x1b[2J", panel="Task progress")
        result = self.stream.getvalue()
        self.assertIn("╭─ Task progress", result)
        self.assertIn("[F001]", result)
        self.assertNotIn("\x1b[2J", result)

    def test_preview_uses_every_check_and_quotes_only_as_needed(self):
        quality = {"modules": ["domain", "pricing", "inventory", "order-app"],
                   "checks": [{"argv": ["./gradlew", "clean", "build"]}, {"argv": ["lint", "a b"]}],
                   "red": {"argv": ["./gradlew", ":{module}:test", "--tests", "{suite}"]}}
        preview = init_display.checks(".verrun/verrun.toml", quality)
        self.assertIn("domain · pricing · inventory · order-app", preview)
        self.assertIn("./gradlew clean build", preview)
        self.assertIn("lint 'a b'", preview)
        self.assertIn("./gradlew ':{module}:test' --tests '{suite}'", preview)
        self.assertIn("does not start a build", preview)
        self.assertNotIn(progress.BOLD_CYAN, preview)
        self.assertIn(progress.BOLD_CYAN + "verrun setup", ui.next_steps(["verrun setup"]))
        self.assertIn("\x1b[95m.verrun/verrun.toml", preview)
        del quality["modules"]
        self.assertNotIn("Modules", init_display.checks("file", quality))

    def test_help_preserves_every_option_and_leaves_explicit_files_plain(self):
        parser = commands.build_parser()
        file = StringIO()
        parser.print_help(file=file)
        self.assertEqual(file.getvalue(), parser.format_help())
        parser.print_help()
        shown = self.stream.getvalue()
        self.assertIn("╭─ Help", shown)
        self.assertIn(progress.BOLD_CYAN + "usage:", shown)
        for line in file.getvalue().splitlines():
            self.assertIn(line, shown)

    def test_files_show_kept_separately_from_changes_and_missing_items(self):
        rows = init_display.files({"README.md": "present, kept", "AGENTS.md": "missing"},
                                  {"settings": "written from proposal"}, {"settings": "shared"})
        self.assertTrue(rows[0].endswith(progress.RESET))
        self.assertNotIn(progress.GREEN_BOLD, rows[1])
        self.assertIn(progress.YELLOW + "missing", rows[2])
        self.assertIn(progress.GREEN_BOLD + "written", rows[3])
        self.assertIn("shared", rows[3])

    def test_default_is_visible_and_enter_keeps_the_same_decision(self):
        for default, word in ((False, "No"), (True, "Yes")):
            asked = []
            result = ui.ask_yes_no(lambda p: asked.append(p) or "", "Save?", default=default, explain_default=True)
            self.assertIs(result, default)
            self.assertIn("Enter = " + word, asked[0])
            self.assertIn(progress.BOLD_YELLOW, asked[0])
