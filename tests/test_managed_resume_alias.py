"""The short resume command must preserve the saved order and the terminal decision."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_managed_feature as managed
from verrun import main as app
from verrun.core import Blocked
from verrun.features import receipts, runner


class ResumeAlias(managed.Fixture):
    title = "Skill ut lesemodellen"
    slug = "skill-ut-lesemodellen"

    def setUp(self):
        super().setUp()
        self.enterContext(redirect_stdout(StringIO()))
        self.tty = self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.ci = self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.ask = self.enterContext(patch.object(app, "terminal_answer", return_value="yes"))
        self.launch = app.main
        self.dispatch = self.enterContext(patch.object(app, "main", return_value=2))

    def prepare(self):
        plan = self.home / "plan.json"
        plan.write_text(json.dumps({"version": 1, "requirements": ["R1"], "parts": [
            {"id": "F001", "title": "Extract helper", "requirements": ["R1"], "dependencies": [],
             "requires_source": [], "implementation_files": ["src/helper.py"], "test_files": ["tests/test_new.py"]}]}))
        with patch.object(runner, "uuid4") as ident:
            ident.return_value.hex = self.key[8:]
            self.assertEqual(self.launch(["refactor", str(plan), "--name", self.title, "--auto"], self.root), 2)
        self.ask.reset_mock()
        self.dispatch.reset_mock()

    def test_resume_by_title_slug_or_id_reuses_order_but_never_old_permissions(self):
        self.prepare()
        personal = self.root / self.local
        personal.write_text(personal.read_text().replace(" = true", " = false"))
        self.assertEqual(self.launch(["feature", "--resume", self.key], self.root), 2)
        original = self.dispatch.call_args
        self.assertNotIn("--subscription-only", original.args[0])
        for value, flags in ((self.title.upper(), ["--auto"]), (self.slug, []), (self.key, ["--auto"])):
            with self.subTest(value=value):
                self.assertEqual(self.launch(["resume", value, *flags], self.root), 2)
                self.assertEqual(self.dispatch.call_args, original)
                self.assertIn("Continue the saved feature", self.ask.call_args.args[0])
        self.assertEqual(self.ask.call_count, 4)
        self.assertEqual(self.dispatch.call_count, 4)
        flags = ["--subscription-only", "--authorize-claude"]
        self.assertEqual(self.launch(["resume", self.title, "--auto", *flags], self.root), 2)
        self.assertEqual(self.dispatch.call_args.args[0], original.args[0] + flags)
        self.assertNotIn(" = true", personal.read_text())

    def test_auto_cannot_replace_a_live_owner_confirmation(self):
        self.prepare()
        for terminal, ci in ((False, False), (True, True)):
            self.tty.return_value, self.ci.return_value = terminal, ci
            with self.assertRaisesRegex(Blocked, "interactive terminal"):
                self.launch(["resume", self.title, "--auto"], self.root)
        self.ask.assert_not_called()
        self.tty.return_value, self.ci.return_value = True, False
        self.ask.return_value = ""
        with self.assertRaisesRegex(Blocked, "Declined"):
            self.launch(["resume", self.title, "--auto"], self.root)
        self.dispatch.assert_not_called()

    def test_task_only_options_are_never_silently_dropped(self):
        with patch.object(runner, "run", side_effect=AssertionError("unexpected resume")):
            for flags in (["--dry-run"], ["--non-interactive"], ["--interactive"], ["--recheck"],
                          ["--from-commit", "HEAD"], ["--retry-agent"], ["--auto", "--max-calls", "0"],
                          ["--pipeline", "standard"], ["--verbose"], ["--provider", "codex"]):
                with self.subTest(flags=flags), self.assertRaisesRegex(Blocked, "feature --resume " + self.key):
                    self.launch(["resume", self.key, *flags], self.root)
        self.ask.assert_not_called()

    def test_ordinary_tasks_keep_their_options_and_shared_titles_are_ambiguous(self):
        def load(root, cfg):
            cfg["tasks"]["F001"] = {"id": "F001", "title": self.title}

        receipt = {"id": self.key, "title": self.title, "slug": self.slug}
        with patch.object(app, "load_tasks", load), patch.object(receipts, "records", return_value=[receipt]), \
                patch.object(app, "_task_command", return_value=17) as task:
            self.assertEqual(self.launch(["resume", "F001", "--retry-agent"], self.root), 17)
            self.assertTrue(task.call_args.args[4].retry_agent)
            with self.assertRaisesRegex(Blocked, "More than one matching name"):
                self.launch(["resume", self.title, "--auto"], self.root)
            task.assert_called_once()
        self.ask.assert_not_called()
        self.dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
