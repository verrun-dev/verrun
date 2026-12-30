"""Select a single unfinished feature in the original checkout, without guessing between saved orders."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked
from verrun.features import private
from verrun.providers import Providers


class SavedFeatureTest(unittest.TestCase):
    first = "feature-012345abcdef"
    second = "feature-012345abcdea"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(self.home)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no live models")))
        self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.ask = self.enterContext(patch.object(app, "terminal_answer", return_value="yes"))
        self.enterContext(redirect_stdout(StringIO()))
        self.root = self.home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.git("init", "-qb", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=Test", "-c", "user.email=owner@example.invalid", "commit", "-qm", "fixture")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def start(self):
        plan = self.home / "plan.json"
        plan.write_text(json.dumps({"version": 1, "requirements": ["R1"], "parts": [
            {"id": "F001", "title": "Extract helper", "requirements": ["R1"], "dependencies": [],
             "requires_source": [], "implementation_files": ["src/helper.py"], "test_files": ["tests/test_new.py"]}]}))
        main = app.main
        with patch.object(app, "main", return_value=2) as run, patch("verrun.features.runner.uuid4") as ident:
            ident.return_value.hex = self.first[8:]
            self.assertEqual(main(["refactor", str(plan), "--auto"], self.root), 2)
            return run.call_args

    def test_no_id_resumes_the_same_order_with_confirmation_and_rechecks_source(self):
        original = self.start()
        main = app.main
        with patch.object(app, "main", return_value=2) as run:
            self.assertEqual(main(["feature", "--resume"], self.root), 2)
            self.assertEqual(run.call_args, original)
            self.assertIn(self.first, self.ask.call_args.args[0])
            self.assertIn("Continue the saved feature", self.ask.call_args.args[0])
            (self.root / "src/calc.py").write_text("changed = True\n")
            with self.assertRaisesRegex(Blocked, "source or its settings"):
                main(["feature", "--resume"], self.root)
            self.assertEqual(run.call_count, 1)

    def test_only_this_checkout_and_no_existing_result_branch(self):
        for root, key in ((self.home / "elsewhere", self.first), (self.root, self.second)):
            target = private.location(root, key, create=True)
            target.mkdir(mode=0o700)
            target.with_suffix(".json").write_text("{}")
        self.git("branch", "verrun/" + self.second)
        with self.assertRaisesRegex(Blocked, "No unfinished feature"):
            app.main(["feature", "--resume"], self.root)
        self.ask.assert_not_called()

    def test_ambiguity_offers_exact_keys_before_reading_either_order(self):
        for key in (self.first, self.second):
            target = private.location(self.root, key, create=True)
            target.mkdir(mode=0o700)
            target.with_suffix(".json").write_text("not a record")
        with self.assertRaises(Blocked) as raised:
            app.main(["feature", "--resume"], self.root)
        for key in (self.first, self.second):
            self.assertIn("feature --resume " + key, str(raised.exception))
        self.ask.assert_not_called()

    def test_auto_selection_does_not_accept_replacement_inputs_or_skip_checks(self):
        for flags in (["--acceptance", "other.py"], ["--kind", "refactor"], ["--no-check"], ["--compose"]):
            with self.subTest(flags=flags), self.assertRaises(Blocked):
                app.main(["feature", "--resume", *flags], self.root)
        self.ask.assert_not_called()
