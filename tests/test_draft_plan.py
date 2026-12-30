"""Draft an editable plan and preview it with the real CLI against a local fixture."""
from contextlib import redirect_stdout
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


REQUEST = """# Total
Keep the public API.

## Add precise sums
Handle sums over 32 bits.
- `src/calc.py`
- tests/test_calc.py
- src/amount.py

## Migrate callers
- src/client.py
- tests/test_client.py

## Update the façade
- src/amount.py
- tests/test_total.py
"""


class DraftTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(tmp), XDG_CONFIG_HOME=str(tmp),
                                     GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no models")))
        self.enterContext(patch.object(app, "register_request", side_effect=AssertionError("no new tasks")))
        self.root = tmp / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.git("init", "-qb", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")
        self.file = tmp / "request.md"
        self.file.write_bytes(REQUEST.replace("\n", "\r\n").encode("utf-8-sig"))
        self.output = self.root / "PLAN.json"
        self.flags = ["--file", str(self.file), "--draft-plan", str(self.output)]

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def cli(self, *args):
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(0, app.main(["feature", *args], self.root))
        return out.getvalue()

    def test_offline_draft_matches_real_preview_and_changes_nothing_else(self):
        result = json.loads(self.cli(*self.flags, "--kind", "refactor", "--json"))
        self.assertEqual((result["part_count"], result["kind"], result["start"]),
                         (3, "refactor", self.git("rev-parse", "HEAD")))
        self.assertTrue(result["review_required"])
        parts = json.loads(self.output.read_text())["parts"]
        self.assertEqual(parts[0]["implementation_files"], ["src/calc.py", "src/amount.py"])
        self.assertEqual(parts[0]["carries"], ["src/calc.py", "tests/test_calc.py"])
        self.assertIn("32 bits", parts[0]["description"])
        self.assertEqual(parts[1]["description"], "# Total\nKeep the public API.")
        self.assertEqual(parts[1]["dependencies"], ["F001"])
        self.assertEqual(parts[2]["carries"], ["src/amount.py"])
        self.assertEqual(parts[2]["requires_source"], ["F001", "F002"])
        preview = json.loads(self.cli("--plan", str(self.output), "--kind", "refactor", "--json"))
        self.assertEqual(preview["requirements"], ["R1", "R2", "R3"])
        self.assertEqual(preview["parts"][-1]["title"], "Update the façade")
        self.assertEqual(self.git("status", "--porcelain"), "?? PLAN.json")
        self.assertFalse((self.root / ".verrun/local").exists())
        text = self.cli("--file", str(self.file), "--draft-plan", "other file.json")
        self.assertIn("feature --plan 'other file.json' --kind feature", text)
        self.assertIn("Review requirements", text)
        self.assertEqual(self.output.read_bytes(), (self.root / "other file.json").read_bytes())

    def test_owner_sees_large_part_warning(self):
        self.file.write_text("## Large part\n- tests/test_calc.py\n" +
                             "".join(f"- src/calc{n}.py\n" for n in range(15)))
        self.assertIn("Owner review for size: F001", self.cli(*self.flags))

    def test_ambiguous_flags_cannot_register_or_prepare(self):
        for extra in (["--auto"], ["--describe"], ["--plan", "other.json"], ["--prepare", "clone"],
                      ["--acceptance", "check"], ["--subscription-only"], ["title"], ["--non-interactive"]):
            with self.subTest(extra=extra), self.assertRaises(Blocked):
                self.cli(*self.flags, *extra)
        with self.assertRaises(Blocked):
            self.cli("--draft-plan", str(self.output))
        self.assertFalse(self.output.exists())

    def test_invalid_requests_and_real_scope_failures_leave_no_draft(self):
        for value in ("Only prose", "## Empty", "- src/wrong.py\n" + REQUEST, REQUEST + "\n- src/*.py",
                      REQUEST + "\n- ../bad.py", REQUEST + "\n- .verrun/local/file.py", REQUEST + "\n- src/.env.py",
                      REQUEST + "\n- lib/wrong.py", REQUEST + "\n- src/amount.py", REQUEST + "\n```",
                      REQUEST.replace("Migrate callers", "Add precise sums"), REQUEST + "x" * 32769,
                      REQUEST + "\nBearer\t" + "x" * 38):
            self.file.write_text(value)
            with self.subTest(length=len(value)), self.assertRaises(Blocked):
                self.cli(*self.flags)
            self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_code_block_is_text_and_names_neither_parts_nor_files(self):
        block = "````markdown\n## Not a part\n```sh\n- src/not_a_file.py\n```\n````\n"
        self.file.write_text(REQUEST.replace("Handle sums over 32 bits.\n", "Handle sums over 32 bits.\n" + block))
        self.assertEqual(json.loads(self.cli(*self.flags, "--json"))["part_count"], 3)
        parts = json.loads(self.output.read_text())["parts"]
        self.assertIn(block.strip(), parts[0]["description"])
        self.assertEqual(parts[0]["implementation_files"], ["src/calc.py", "src/amount.py"])

    def test_output_is_exclusive_and_avoids_protected_paths_and_symlinks(self):
        self.output.write_text("owner's file")
        with self.assertRaises(Blocked):
            self.cli(*self.flags)
        self.assertEqual(self.output.read_text(), "owner's file")
        (self.root / "link").symlink_to(self.root.parent)
        (self.root / "link.json").symlink_to(self.output)
        for path in (".git/PLAN.json", ".verrun/PLAN.json", "src/.env.json", "../PLAN.json",
                     "link/PLAN.json", "link.json", "not-markdown.txt", str(self.root.parent / "PLAN.json")):
            with self.subTest(path=path), self.assertRaises(Blocked):
                self.cli("--file", str(self.file), "--draft-plan", path)
        self.assertFalse((self.root.parent / "PLAN.json").exists())
        self.assertEqual(self.output.read_text(), "owner's file")

    def test_neither_a_protected_input_nor_a_deleted_tracked_target_is_usable(self):
        secret = self.root / ".verrun" / "request.md"
        secret.write_text(REQUEST)
        with self.assertRaises(Blocked):
            self.cli("--file", str(secret), "--draft-plan", str(self.output))
        self.output.write_text("committed")
        self.git("add", "PLAN.json")
        self.git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "owner plan")
        self.output.unlink()
        with self.assertRaises(Blocked):
            self.cli(*self.flags)
        self.assertFalse(self.output.exists())
