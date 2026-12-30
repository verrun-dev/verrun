"""A typed request and an owner-supplied Markdown file both follow the normal new-task path."""
from contextlib import redirect_stdout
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
