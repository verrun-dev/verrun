"""One personal check per project. No implicit choice of programs from Markdown or the repository."""
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked, load_config
from verrun.features import composer
from verrun.providers import Providers


class AcceptanceDefaultTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(self.home)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no models")))
        self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.ask = self.enterContext(patch.object(app, "terminal_answer", return_value="yes"))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.root = self.home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.enterContext(chdir(self.root))
        self.shared = Path(".verrun/verrun.toml")
        self.local = Path(".verrun/verrun.local.toml")
        self.path = "acceptance/total.py"
        Path("acceptance").mkdir()
        for name in (self.path, "acceptance/alternate.py"):
            Path(name).write_text("raise AssertionError('the test must not execute acceptance')\n")
        for cmd in (["init", "-qb", "main"], ["add", "-A"],
                    ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"]):
            subprocess.check_call(["git", *cmd])
        self.local.write_text("[verrun]\nsubscription_confirmed = true\nclaude_authorized = false\n")
        self.plan = self.home / "plan.json"
        self.plan.write_text(json.dumps({"version": 1, "requirements": ["R1"], "parts": [
            {"id": "F001", "title": "Extract helper", "requirements": ["R1"], "dependencies": [],
             "requires_source": [], "implementation_files": ["src/helper.py"], "test_files": ["tests/test_new.py"]}]}))

    def config(self, path):
        self.assertEqual(app.main(["config", "acceptance", path], self.root), 0)

    def test_setting_is_personal_reversible_and_not_consent(self):
        shared = self.shared.read_bytes()
        self.config(self.path)
        settings = load_config(self.shared)["verrun"]
        self.assertEqual(settings["feature_acceptance"], self.path)
        self.assertTrue(settings["subscription_confirmed"])
        self.assertFalse(settings["claude_authorized"])
        self.assertNotIn("feature_acceptance", load_config(self.shared, include_local=False)["verrun"])
        self.assertEqual(app.main(["config"], self.root), 0)
        self.assertIn(self.path, self.output.getvalue())
        self.config("off")
        self.assertNotIn("feature_acceptance", load_config(self.shared)["verrun"])
        self.assertEqual(self.shared.read_bytes(), shared)
        self.ask.assert_not_called()

    def test_shared_file_cannot_choose_an_executable(self):
        self.shared.write_text(self.shared.read_text() + '\n[verrun]\nfeature_acceptance = "other.py"\n')
        with self.assertRaisesRegex(Blocked, "feature_acceptance"):
            load_config(self.shared)

    def test_refuse_missing_uncommitted_or_workspace_program_without_saving(self):
        before = self.local.read_bytes()
        Path("uncommitted.py").write_text("pass")
        for name in ("missing.py", "../escape", "src/calc.py", "uncommitted.py"):
            with self.subTest(name=name), self.assertRaises(Blocked):
                self.config(name)
            self.assertEqual(self.local.read_bytes(), before)

    def test_check_is_shown_at_confirmation_and_pinned_on_resume(self):
        self.config(self.path)
        launch = app.main
        with patch.object(app, "main", return_value=2) as run:
            self.assertEqual(launch(["feature", str(self.plan), "--auto"], self.root), 2)
            self.assertIn(self.path, self.ask.call_args.args[0])
            original = run.call_args
            self.assertEqual(launch(["config", "acceptance", "acceptance/alternate.py"], self.root), 0)
            self.assertEqual(launch(["feature", "--resume"], self.root), 2)
            self.assertEqual(run.call_args, original)
            self.assertIn(self.path, self.ask.call_args.args[0])
            self.assertNotIn("alternate.py", self.ask.call_args.args[0])

    def test_stale_check_stops_before_call_for_large_task_but_not_small_registration(self):
        self.config(self.path)
        Path("acceptance/extra.py").write_text("pass")
        self.assertEqual(app.main(["feature", "Adjust wording", "--non-interactive"], self.root), 0)
        with self.assertRaisesRegex(Blocked, "acceptance|Acceptance"):
            app.main(["refactor", "Move 60 files"], self.root)
        self.ask.assert_not_called()

    def test_markdown_with_one_planned_part_keeps_the_owners_check(self):
        self.config(self.path)
        Path("SPEC.md").write_text("Move 60 files. Acceptance: acceptance/alternate.py")
        launch = app.main
        plan = SimpleNamespace(document=json.loads(self.plan.read_text()), kind="single", calls=0, specs={}, details={})
        with patch.object(app, "main", return_value=2) as dispatch, patch.object(composer, "compose", return_value=plan):
            self.assertEqual(launch(["refactor", "SPEC.md"], self.root), 2)
        self.assertIn(self.path, self.ask.call_args.args[0])
        self.assertNotIn("alternate.py", self.ask.call_args.args[0])
        self.assertEqual(dispatch.call_args.args[0][:3], ["run-all", "--isolated", "--integrate"])

    def test_explicit_path_wins_and_confirmation_remains_required(self):
        self.config(self.path)
        self.ask.return_value = ""
        with self.assertRaisesRegex(Blocked, "Declined"):
            app.main(["refactor", str(self.plan), "--auto", "--acceptance", "acceptance/alternate.py"], self.root)
        self.assertIn("acceptance/alternate.py", self.ask.call_args.args[0])
        self.assertNotIn(self.path, self.ask.call_args.args[0])
