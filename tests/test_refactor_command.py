"""The short refactor entry point shares the feature flow without granting permissions."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked
from verrun.features import funnel
from verrun.providers import Providers


class RefactorCommandTest(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(temp), XDG_CONFIG_HOME=str(temp)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("unexpected model call")))
        self.enterContext(patch.object(app, "at_terminal", return_value=False))
        self.enterContext(redirect_stdout(StringIO()))
        self.root = temp / "source"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.enterContext(chdir(self.root))
        self.tasks = self.root / ".verrun/local/tasks"

    def test_small_change_registers_as_refactor_without_planning(self):
        self.assertEqual(app.main(["refactor", "Extract the price helper"], self.root), 0)
        self.assertEqual(json.loads((self.tasks / "F001/intake.json").read_text())["kind"], "refactor")
        self.assertEqual(app.main(["feature", "--kind", "refactor", "Extract the price helper"], self.root), 0)
        self.assertFalse((self.tasks / "F002").exists())

    def test_large_markdown_requires_the_same_confirmation_before_planning(self):
        Path("SPEC.md").write_text("Move 60 files into separate packages")
        for prefix in (["refactor"], ["feature", "--kind", "refactor"]):
            with self.assertRaisesRegex(Blocked, "interactive terminal"):
                app.main([*prefix, "SPEC.md"], self.root)
        self.assertFalse(self.tasks.exists())

    def test_markdown_preserves_kind_and_acceptance_without_adding_permissions(self):
        Path("SPEC.md").write_text("Reorganize six modules")
        with patch.object(funnel, "try_run", return_value=2) as route:
            self.assertEqual(app.main(["refactor", "SPEC.md", "--acceptance", "acceptance/check.py"], self.root), 2)
        args = route.call_args.args[3]
        self.assertEqual((args.kind, args.description, args.acceptance),
                         ("refactor", "Reorganize six modules", "acceptance/check.py"))
        self.assertFalse(args.auto or args.subscription_only or args.authorize_claude)
        self.assertFalse(self.tasks.exists())

    def test_direct_plan_is_previewed_by_default_and_keeps_kind(self):
        from verrun.cli_commands import feature
        with patch.object(feature, "run", return_value={}) as preview, patch.object(feature, "text", return_value=""):
            self.assertEqual(app.main(["refactor", "PLAN.json"], self.root), 0)
        args = preview.call_args.args[2]
        self.assertEqual((args.kind, args.file, args.auto), ("refactor", Path("PLAN.json"), False))
