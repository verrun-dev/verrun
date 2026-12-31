"""An early yes during first use must keep the same request open without writing to Git."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from isolated_git import isolated_git
from verrun import main as app
from verrun.core import Blocked


class FirstSettings(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_git(folder / "home"))
        self.root = folder / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "--", "src", "tests", ".verrun/.gitignore")
        self.git("commit", "-qm", "project before shared settings")
        (self.root / ".verrun/verrun.local.toml").write_text("[verrun]\nsubscription_confirmed = true\n")
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.enterContext(patch.object(app, "setup", side_effect=AssertionError("repeated setup")))
        self.enterContext(patch.object(app.Providers, "invoke", side_effect=AssertionError("live model")))
        self.plan = self.enterContext(patch.object(app, "terminal_answer", return_value="n"))
        self.answer = self.enterContext(patch("builtins.input"))

    def git(self, *args):
        return subprocess.check_output(["git", "--no-pager", *args], cwd=self.root).decode().strip()

    def test_early_yes_then_owner_commit_continues_original_request(self):
        initial = self.git("rev-parse", "HEAD")

        def answer(prompt):
            self.assertIn("Continue after committing", prompt)
            if self.answer.call_count == 1:
                return "y"
            self.assertEqual(self.git("rev-parse", "HEAD"), initial)
            self.assertIn(".verrun/verrun.toml is still missing from HEAD", self.out.getvalue())
            self.git("add", "--", ".verrun/verrun.toml")
            self.git("commit", "-qm", "reviewed shared settings")
            return "yes"

        self.answer.side_effect = answer
        with self.assertRaisesRegex(Blocked, "Declined"):
            app.main(["feature", "Change 60 files"], self.root)
        self.assertEqual(self.answer.call_count, 2)
        self.plan.assert_called_once()
        self.assertIn("read-only copy", self.plan.call_args.args[0])

    def test_staging_is_not_a_commit_and_enter_still_stops(self):
        self.git("add", "--", ".verrun/verrun.toml")
        initial = self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")
        self.answer.side_effect = ["yes", "y", ""]
        self.assertEqual(app.main(["feature", "Change 60 files"], self.root), 1)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), initial)
        self.assertIn("No task registered", self.out.getvalue())
        self.plan.assert_not_called()
