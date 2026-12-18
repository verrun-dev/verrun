"""verrun new --check and refine --check trust a record of verrun check only for this exact source.

The repository is the fixture in fixtures/python-project. Every process is real: Git, python3 and the engine's
unittest runner. A passing verrun check writes the record; then one tracked source file changes, and the gate before
the first model call must run the checks once, because a passed record of another source says nothing about this one.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import check, precheck, readiness
from verrun import main as app
from verrun.core import load_config

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
PASS_LINE = "[CHECK] Project checks pass on the source · "


class TrustsOnlyThisSource(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        self.local = self.root / self.cfg["verrun"]["local_directory"]
        self.cache = self.local / "cache/consumers"
        answer = readiness.read(self.root, self.cfg, self.local)
        self.assertEqual(answer[0], "current", answer)
        self.assertTrue(answer[1]["passed"], "the real verrun check passed and recorded it")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def check(self):
        """verrun check as a person runs it. No provider may be built or started, and nothing may be asked."""
        out, err = StringIO(), StringIO()
        never = AssertionError("verrun check called a provider or asked for an answer")
        with patch("verrun.main.Providers", side_effect=never), patch("verrun.providers.Providers.invoke", side_effect=never), \
                patch("verrun.main.terminal_confirm", side_effect=never), \
                patch("verrun.main.model_confirm", side_effect=never), \
                patch("verrun.main.terminal_answer", side_effect=never), redirect_stdout(out), redirect_stderr(err):
            code = app.main(["check"], self.root)
        return code, out.getvalue() + err.getvalue()

    def gate(self):
        """The gate before the first model call, with the real check.run counted."""
        lines = []
        out, err = StringIO(), StringIO()
        with patch.object(check, "run", wraps=check.run) as run, redirect_stdout(out), redirect_stderr(err):
            going_on = precheck.gate(self.root, self.cfg, self.local, self.cache, {"kind": "bug"}, "F001", lines.append)
        return going_on, run.call_count, lines


class ChangedSourceTest(TrustsOnlyThisSource):
    def test_a_changed_tracked_source_file_means_one_run_of_the_checks(self):
        path = self.root / "src/calc.py"
        path.write_text(path.read_text() + "\n# changed\n")
        answer = readiness.read(self.root, self.cfg, self.local)
        self.assertEqual((answer[0], answer[2]), ("stale", [readiness.SOURCE_REASON]), answer)
        self.assertTrue(answer[1]["passed"])
        going_on, calls, lines = self.gate()
        self.assertTrue(going_on, lines)
        self.assertEqual(calls, 1, "[F080 regression] a passed record of another source must not be trusted")
        self.assertEqual([line.startswith(PASS_LINE) for line in lines], [True],
                         "[F080 regression] the one real run says its pass line once: " + repr(lines))
        answer = readiness.read(self.root, self.cfg, self.local)
        self.assertEqual(answer[0], "current", "[F080 regression] the run rewrote the record for the changed source")
        self.assertTrue(answer[1]["passed"])


class UnchangedSourceTest(TrustsOnlyThisSource):
    def test_an_unchanged_source_means_no_run(self):
        going_on, calls, lines = self.gate()
        self.assertTrue(going_on, lines)
        self.assertEqual(calls, 0, "a current record that passed is trusted")
        self.assertEqual(lines, [], "a trusted record says nothing")


if __name__ == "__main__":
    unittest.main()
