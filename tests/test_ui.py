"""Onboarding presentation and answers, with synthetic tools and no provider process."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main, onboarding, ui
from verrun.core import load_config


class Terminal(StringIO):
    def isatty(self):
        return True


class PresentationTest(unittest.TestCase):
    def test_plain_surfaces_and_ansi_palette(self):
        for stream, env, styled in ((StringIO(), {}, False), (Terminal(), {"NO_COLOR": ""}, False),
                                    (Terminal(), {"TERM": "dumb"}, False), (Terminal(), {"CI": "1"}, False),
                                    (Terminal(), {}, True)):
            with self.subTest(env=env, styled=styled), redirect_stdout(stream), patch.dict(os.environ, env, clear=True):
                self.assertEqual(ui.enabled(), styled)
                text = "\n".join([ui.header("setup", "/work/calc", "Local settings"),
                                  ui.fmt_path(".verrun/verrun.toml"), ui.cmd_block([("verrun check", "test")]),
                                  ui.badge("warn", "pending"), ui.badge("ok", "confirmed"),
                                  ui.footer("error", "Setup aborted", rule=True)])
                self.assertIn("Verrun setup · calc", text)
                self.assertIn("✗ Setup aborted", text)
                self.assertIn("─" * ui.width(78) + ("\x1b[0m" if styled else "") + "\n", text)
                self.assertEqual("\x1b" in text, styled)
                plain, count = re.subn(r"\x1b\[(?:0|1|2|31|32|33|35|36|1;3[1236])m", "", text)
                self.assertEqual(bool(count), styled)
                self.assertNotIn("\x1b", plain)
                self.assertIn("\n    verrun check\n    # test" if stream.isatty() and env.get("TERM") != "dumb"
                              else "\n    verrun check   # test", plain)
                self.assertEqual(len(plain.splitlines()[0]), ui.width(78))

    def test_paths_compact_only_the_directory(self):
        path = "/home/owner/.nvm/versions/node/v22.23.4/longer/bin/claude"
        self.assertEqual(ui.fmt_path(path, home="/home/owner"), "~/.nvm/…/bin/claude")
        self.assertEqual(ui.fmt_path(path, home="/home/owner", max_dir=None), path)
        self.assertEqual(ui.fmt_path("/home/owner2/bin/agy", home="/home/owner"), "/home/owner2/bin/agy")

    def test_a_path_is_shown_as_it_is_where_the_system_names_no_home_directory(self):
        # An isolated build has no HOME and cannot read the user record: Path.home() raises there.
        with patch.object(ui.Path, "home", side_effect=RuntimeError("Could not determine home directory.")):
            self.assertEqual(ui.fmt_path(".verrun/verrun.toml"), ".verrun/verrun.toml")
            self.assertEqual(ui.fmt_path("/opt/tools/bin/claude"), "/opt/tools/bin/claude")
        self.assertEqual(ui.fmt_path("/home/owner/bin/agy", home="/home/owner"), "~/bin/agy")

    def test_roles_wrap_at_the_assignment_column_without_splitting_words(self):
        roles = {"codex": ["developer", "orchestrator", "planner", "refiner"],
                 "claude": ["architect", "code_reviewer", "security_reviewer"],
                 "gemini": ["documentation", "test_writer", "tester"]}
        with patch.dict(os.environ, {"COLUMNS": "55"}), redirect_stdout(StringIO()):
            lines = ui.role_table(roles, roles, {"gemini": "model catalog available"}).splitlines()
        column = lines[0].index("Assigned roles")
        self.assertEqual([line.split()[1] for line in lines[1:] if line[:column].strip()], list(roles))
        self.assertTrue(all(line[column:] and line[column] != " " and len(line) <= 55 for line in lines[1:]))
        self.assertIn("security_reviewer", "\n".join(lines))
        self.assertIn("test_writer", "\n".join(lines))
        self.assertIn("catalog ready", "\n".join(lines))

    def test_default_and_invalid_answers_are_distinct(self):
        out = []
        self.assertFalse(ui.ask_yes_no(lambda _: "", "Allow access?"))
        self.assertTrue(ui.ask_yes_no(lambda _: "", "Continue?", default=True))
        ask = Mock(side_effect=["maybe", "1", "Yes"])
        self.assertTrue(ui.ask_yes_no(ask, "Allow access?", out=out.append))
        self.assertEqual(ask.call_args.args[0], "? Allow access? [y/N]: ")
        self.assertEqual(len(out), 2)
        self.assertFalse(ui.ask_yes_no(lambda _: "bad", "Continue?", default=True, out=out.append))
        with self.assertRaises(EOFError):
            ui.ask_yes_no(Mock(side_effect=EOFError), "Allow access?")

    def test_choice_accepts_number_or_name_and_never_invents_a_choice(self):
        options = [("terminal", "this terminal"), ("vscode", "VS Code")]
        for answer in ("vScode", "2", ""):
            self.assertEqual(ui.ask_choice(lambda _: answer, "Viewer?", options, default="vscode", out=Mock()), "vscode")
        ask = Mock(return_value="3")
        self.assertIsNone(ui.ask_choice(ask, "Viewer?", options, out=Mock()))
        self.assertEqual(ask.call_count, 3)

    def test_yes_is_a_free_reminder_once_then_the_three_attempt_limit_applies(self):
        ask = Mock(side_effect=["yes", "y", "gemini", "no"])
        lines = []
        result = ui.ask_providers(ask, ["codex"], ["codex", "gemini"], {}, {}, out=lines.append)
        self.assertIsNone(result)
        said = "\n".join(lines)
        self.assertEqual(said.count("Did you mean all"), 1)
        self.assertIn("gemini (agy) is not signed in here", said)
        self.assertIn("Too many invalid answers (3/3)", said)


class OnboardingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        binary = str(Path.home() / ".nvm/versions/node/v22.23.4/local/bin/claude")
        with patch.object(onboarding, "capabilities", return_value=(binary, "3.0.0")), \
                patch.object(onboarding, "sign_in_status", return_value=("signed in", "synthetic")):
            self.found = onboarding.survey(self.root, self.cfg, which=lambda name: "/bin/" + name, auth=True)

    def test_invalid_provider_aborts_before_consents_or_settings(self):
        lines = []
        ask = Mock(side_effect=["bad", "bad", "bad"])
        with patch.object(onboarding, "survey", return_value=self.found):
            result = onboarding.setup(self.root, self.cfg, ask=ask, out=lines.append)
        self.assertEqual(result, 1)
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())
        self.assertEqual(ask.call_count, 3)
        text = "\n".join(lines)
        self.assertEqual(text.count("Verrun setup · calc"), 1)
        self.assertNotIn("Credential variables", text)
        self.assertNotIn("Verrun doctor ·", text)
        self.assertIn("✗ Setup aborted · nothing written to .verrun/verrun.local.toml", text)
        self.assertTrue(text.endswith("─" * ui.width(78) + "\n"))

    def test_doctor_only_abbreviates_paths_in_its_compact_text_view(self):
        binary = self.found["providers"]["claude"]["path"]
        for flags in ([], ["--verbose"], ["--json"]):
            with self.subTest(flags=flags), patch.object(main, "survey", return_value=self.found), \
                    patch.object(main.readiness, "doctor_line", return_value=None), redirect_stdout(Terminal()) as stream:
                self.assertEqual(main.main(["doctor", "--auth", *flags], self.root), 1)
                text = stream.getvalue()
                if flags == ["--json"]:
                    self.assertNotIn("\x1b", text)
                    self.assertEqual(json.loads(text)["providers"]["claude"]["path"], binary)
                else:
                    self.assertIn("Verrun doctor · calc", text)
                    self.assertNotIn("Verrun check ·", text)
                    self.assertIn(binary if flags else "~/.nvm/…/bin/claude", re.sub(r"\x1b\[[0-9;]+m", "", text))
