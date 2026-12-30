"""A typed request and an owner-supplied Markdown file both follow the normal new-task path."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked
from verrun.providers import Providers


class FeatureInputTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.tmp), XDG_CONFIG_HOME=str(self.tmp)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("unexpected model")))
        self.enterContext(patch.object(app, "at_terminal", return_value=False))
        self.root = self.tmp / "source"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.tasks = self.root / ".verrun/local/tasks"
        self.file = self.tmp / "my request.md"
        self.text = "# Beregn påslag\n\n## Krav\n- Godta 4 000 000 000\n- Behold `amount_cents`\n"
        self.file.write_bytes(self.text.replace("\n", "\r\n").encode("utf-8-sig"))

    def run_cli(self, *args):
        with redirect_stdout(StringIO()):
            return app.main(list(args), self.root)

    def meta(self, key):
        return json.loads((self.tasks / key / "intake.json").read_text())

    def test_short_form_uses_new_task_and_duplicates(self):
        self.assertEqual(self.run_cli("feature", "Render results.json"), 0)
        self.assertEqual(self.run_cli("new", "feature", "Render results.json"), 0)
        self.assertEqual(self.meta("F001")["kind"], "feature")
        self.assertFalse((self.tasks / "F002").exists())

    def test_request_file_preserves_markdown_and_works_with_new(self):
        self.assertEqual(self.run_cli("feature", "--file", str(self.file), "--priority", "P1"), 0)
        self.assertEqual(self.run_cli("new", "feature", "--file", str(self.file)), 0)
        self.assertEqual(self.meta("F001")["title"], "Beregn påslag")
        self.assertEqual(self.meta("F001")["priority"], "P1")
        self.assertIn(self.text, (self.tasks / "F001/SPEC.md").read_text())
        self.assertFalse((self.tasks / "F002").exists())
        self.assertEqual(self.run_cli("new", "bug", "Fix rounding", "--file", str(self.file),
                                      "--requires-source", "F001"), 0)
        self.assertEqual(self.meta("F002")["kind"], "bug")
        self.assertEqual(self.meta("F002")["requires_source"], ["F001"])
        self.assertIn("Fix rounding\n\n" + self.text, (self.tasks / "F002/SPEC.md").read_text())
        self.file.write_text("Updated later")
        self.assertIn(self.text, (self.tasks / "F001/SPEC.md").read_text())

    def test_positional_markdown_uses_the_checked_file_path_for_new_and_feature(self):
        example = "# Total\n\n```kotlin\nval total = 4_000_000_000L\n```\n\n~~~text\n## Output\n~~~"
        self.file.write_text(example)
        with chdir(self.tmp):
            spec = Path("SPEC.md")
            spec.write_bytes(example.replace("\n", "\r\n").encode("utf-8-sig"))
            self.assertEqual(self.run_cli("feature", "SPEC.md", "--priority", "P0"), 0)
            self.assertEqual(self.run_cli("new", "SPEC.md"), 0)
            self.assertEqual(self.run_cli("feature", "--file", str(self.file)), 0)
            self.assertEqual(self.meta("F001")["priority"], "P0")
            self.assertIn(example, (self.tasks / "F001/SPEC.md").read_text())
            self.assertFalse((self.tasks / "F002").exists())
            self.file.write_text("# Make totals accurate\n\n" + example)
            self.assertEqual(self.run_cli("new", "bug", self.file.name, "--depends-on", "F001"), 0)
            self.assertEqual(self.meta("F002")["kind"], "bug")
            self.assertEqual(self.meta("F002")["dependencies"], ["F001"])
            self.assertEqual(self.meta("F002")["title"], "Make totals accurate")

    def test_missing_or_unsafe_positional_markdown_never_falls_back_to_task_text(self):
        link = self.tmp / "link.md"
        link.symlink_to(self.file)
        secret = self.tmp / "key.MARKDOWN"
        secret.write_text("Bearer\t" + "z" * 40)
        for command in (["feature"], ["new"], ["new", "refactor"]):
            for path in (self.tmp / "missing.md", self.tmp / "missing file.md", link, secret):
                with self.subTest(command=command, path=path), self.assertRaises(Blocked):
                    self.run_cli(*command, str(path), "--auto")
        self.assertFalse(self.tasks.exists())

    def test_explicit_titles_normal_sentences_and_chained_suggestions_are_never_read_as_files(self):
        with chdir(self.tmp):
            Path("README.md").write_text("# Contents")
            self.assertEqual(self.run_cli("new", "Update README.md"), 0)
            self.assertEqual(self.run_cli("feature", "Original.md", "--file", str(self.file)), 0)
            self.assertEqual(self.run_cli("new", "--", "README.md"), 0)
            with redirect_stdout(StringIO()):
                self.assertEqual(app.main(["new", "bug", "Suggested.md"], self.root, chained=True), 0)
        for index, title in enumerate(("Update README.md", "Original.md", "README.md", "Suggested.md"), 1):
            self.assertEqual(self.meta(f"F{index:03}")["title"], title)
        self.assertIn(self.text, (self.tasks / "F002/SPEC.md").read_text())

    def test_auto_registration_gets_the_markdown_but_the_recorded_command_only_gets_the_filename(self):
        with patch.object(app, "register_request", return_value=17) as register:
            self.assertEqual(self.run_cli("feature", str(self.file), "--auto", "--max-calls", "4"), 17)
            args, invocation = register.call_args.args[-2:]
            self.assertEqual((args.kind, args.auto, args.max_calls), ("feature", True, 4))
            self.assertIn("amount_cents", args.description)
            self.assertIn(str(self.file), invocation.typed)
            self.assertNotIn("amount_cents", invocation.typed)

    def test_auto_respects_existing_limits_and_does_not_expose_file_contents_on_command_line(self):
        with patch.object(app, "register_request", return_value=17) as register:
            self.assertEqual(self.run_cli("feature", "Nytt påslag", "--file", str(self.file),
                                          "--auto", "--max-calls", "6"), 17)
            args, invocation = register.call_args.args[-2:]
            self.assertEqual((args.command, args.kind, args.auto, args.max_calls), ("new", "feature", True, 6))
            self.assertIn("amount_cents", args.description)
            self.assertNotIn("amount_cents", invocation.typed)
        self.assertEqual(self.run_cli("new", "feature", "--file", str(self.file), "--auto",
                                      "--non-interactive"), app.STOPPED)
        self.assertFalse(self.tasks.exists())

    def test_terminal_defaults_to_automatic_for_sentences_and_markdown_only(self):
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app, "register_request", return_value=0) as register:
            for verb in ("feature", "refactor"):
                for request in ("Make totals visible", str(self.file)):
                    self.run_cli(verb, request)
                    args, invocation = register.call_args.args[-2:]
                    self.assertTrue(args.auto and args.automatic_run.person)
                    self.assertFalse(args.subscription_only or args.authorize_claude)
                    self.assertNotIn("--auto", invocation.typed)
                    self.assertNotIn("amount_cents", invocation.typed)
                    self.assertEqual(args.kind, verb)

    def test_implicit_auto_keeps_requested_approvals_and_call_limit(self):
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app, "register_request", return_value=0) as register:
            self.run_cli("feature", "Update receipt", "--ask-at", "final", "--max-calls", "5")
            run = register.call_args.args[-2].automatic_run
            self.assertEqual((run.ask_at, run.limit), (("final",), 5))

    def test_no_implicit_auto_in_scripts_ci_chains_or_manual_tasks(self):
        with patch.object(app, "register_request", return_value=0) as register:
            def manual(*args, chained=False):
                app.main(list(args), self.root, chained=chained)
                self.assertIsNone(register.call_args.args[-2].automatic_run)

            manual("feature", "Add a label")
            with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=True):
                manual("feature", "Add a label")
            with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False):
                manual("feature", "Add a label", "--non-interactive")
                manual("refactor", "Rename local variable", chained=True)
                manual("new", "feature", "Add a label")
                manual("new", "refactor", "Rename local variable")
                local = self.root / ".verrun/verrun.local.toml"
                local.write_text("[verrun]\ninteractive = false\n")
                manual("refactor", "Rename local variable")

    def test_enter_declines_the_real_automatic_build_prompt_before_any_model(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial"]):
            subprocess.run(["git", *args], cwd=self.root, env=env, check=True, capture_output=True)
        local = self.root / ".verrun/verrun.local.toml"
        local.write_text("[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
                         "[strictness]\nprofile = 'standard'\n")
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app, "terminal_answer", return_value="") as ask, \
                patch.object(Providers, "ready", side_effect=AssertionError("no provider CLI")):
            self.assertEqual(self.run_cli("feature", "Make totals visible"), app.STOPPED)
        ask.assert_called_once()
        prompt = ask.call_args.args[0]
        self.assertIn("model budget", prompt)
        self.assertIn("final", prompt)
        self.assertTrue((self.tasks / "F001/intake.json").is_file())
        self.assertFalse((self.root / ".git/refs/heads/verrun/F001").exists())

    def test_missing_consent_keeps_the_request_and_points_to_setup(self):
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app, "terminal_answer", side_effect=AssertionError("no build")), \
                redirect_stdout(StringIO()) as output:
            self.assertEqual(app.main(["refactor", "Extract price helper"], self.root), app.STOPPED)
        self.assertIn("verrun setup", output.getvalue())
        self.assertTrue((self.tasks / "F001/intake.json").is_file())
        self.assertFalse((self.root / ".verrun/verrun.local.toml").exists())

    def test_implicit_auto_does_not_execute_an_offline_plan(self):
        from verrun.cli_commands import feature
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(feature, "run", return_value={}) as preview, patch.object(feature, "text", return_value=""):
            for args in (("feature", "plan.json"), ("refactor", "--plan", "plan.json")):
                self.run_cli(*args)
                self.assertFalse(preview.call_args.args[2].auto)
        self.assertFalse(self.tasks.exists())

    def test_bad_file_never_falls_back_to_title_or_a_live_task(self):
        for value in (b"", b"  ", b"\xff", b"a\0b", b"a" * 32769, b"Bearer\t" + b"x" * 38):
            self.file.write_bytes(value)
            with self.subTest(size=len(value)), self.assertRaises(Blocked):
                self.run_cli("feature", "Test", "--file", str(self.file))
        self.file.unlink()
        for args in (["--file", str(self.file)], ["--plan", "absent.json", "--auto"],
                     ["Test", "--prepare", "dir"], ["--file", str(self.file), "--describe"]):
            with self.subTest(args=args), self.assertRaises(Blocked):
                self.run_cli("feature", *args)
        self.file.symlink_to(self.root / "README.md")
        with self.assertRaises(Blocked):
            self.run_cli("feature", "--file", str(self.file))
        self.assertFalse(self.tasks.exists())
