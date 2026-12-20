"""verrun check leaves a small record of what it found, and readiness says whether it still holds.

The repository is the fixture in fixtures/python-project, as in test_check. Every process is real. The record is
never read by a task: these tests look at the file, at readiness.read and at the two commands that show it.
"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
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

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import __version__, check, readiness
from verrun import main as app
from verrun.cli import cli
from verrun.core import load_config, safe_path

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"


class Readiness(unittest.TestCase):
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
        self.settings = self.root / ".verrun/verrun.toml"
        self.addCleanup(patch.dict(os.environ).stop)
        patch.dict(os.environ).start()
        os.environ.pop("JAVA_HOME", None)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def configure(self, old, new):
        text = self.settings.read_text()
        self.assertIn(old, text)
        self.settings.write_text(text.replace(old, new))

    def command(self, *argv):
        """The command as a person runs it. No provider may be built or started, and nothing may be asked."""
        out, err = StringIO(), StringIO()
        never = AssertionError("a provider was called or an answer was asked for")
        with patch("verrun.main.Providers", side_effect=never), patch("verrun.providers.Providers.invoke", side_effect=never), \
                patch("verrun.main.terminal_answer", side_effect=never), redirect_stdout(out), redirect_stderr(err):
            code = app.main(list(argv), self.root)
        return code, out.getvalue(), err.getvalue()

    def check(self, *flags):
        return self.command("check", *flags)

    def read(self):
        cfg = load_config(self.settings)
        local = safe_path(self.root, cfg["verrun"]["local_directory"])
        return readiness.read(self.root, cfg, local)

    @property
    def record_path(self):
        return self.root / ".verrun/local/check/readiness.json"

    def record(self):
        return json.loads(self.record_path.read_text())


class WrittenRecordTest(Readiness):
    def test_a_passing_run_writes_a_record_that_reads_back_as_current(self):
        code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["readiness"]), (0, ".verrun/local/check/readiness.json"))
        record = self.record()
        self.assertEqual((record["version"], record["engine"], record["passed"]), (1, __version__, True))
        self.assertEqual(record["source"]["commit"], self.git("rev-parse", "HEAD"))
        self.assertEqual(len(record["source"]["fingerprint"]), 64)
        self.assertEqual(len(record["setup"]), 64)
        for key in ("started", "ended"):
            self.assertRegex(record[key], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertLessEqual(record["started"], record["ended"])
        unittest_check, = record["checks"]
        self.assertEqual((unittest_check["name"], unittest_check["passed"], unittest_check["exit_code"],
                          unittest_check["reasons"]), ("UNITTEST", True, 0, []))
        answer = self.read()
        self.assertEqual(answer[0], "current", answer)
        self.assertEqual(answer[1], record)

    def test_the_text_output_of_check_does_not_mention_the_record(self):
        code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        self.assertTrue(self.record_path.is_file())
        self.assertNotIn("readiness", output.lower())

    def test_the_record_is_replaced_and_not_appended(self):
        self.check()
        first = self.record()
        self.check()
        folder = self.record_path.parent
        self.assertEqual(sorted(path.name for path in folder.iterdir() if path.is_file()), ["lock", "readiness.json"],
                         "no temporary file is left behind")
        second = self.record()
        self.assertEqual((second["version"], len(second["checks"])), (1, 1))
        self.assertLessEqual(first["ended"], second["started"])

    def test_a_failing_run_writes_passed_false_with_the_reason_of_the_group(self):
        self.configure('reports = { tests = "build/tests.xml" }', 'reports = { tests = "build/junit/*.xml" }')
        code, output, _ = self.check("--json")
        self.assertEqual(code, 1)
        record = self.record()
        self.assertFalse(record["passed"])
        failing, = record["checks"]
        self.assertEqual((failing["passed"], failing["exit_code"]), (False, 0))
        self.assertEqual(failing["reasons"], [{"group": "tests", "reason": "no report matched build/junit/*.xml"}])
        self.assertEqual(json.loads(output)["readiness"], ".verrun/local/check/readiness.json")

    def test_a_run_stopped_by_a_source_problem_writes_no_record_and_json_says_null(self):
        self.configure('build_directories = ["build", "__pycache__"]',
                       'build_directories = ["build", "__pycache__", "generated"]')
        extra = self.root / "src/generated/tables.py"
        extra.parent.mkdir()
        extra.write_text("x = 1\n")
        code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["readiness"]), (1, None))
        self.assertFalse(self.record_path.exists())


class ReadTest(Readiness):
    def setUp(self):
        super().setUp()
        self.check()

    def test_a_changed_source_file_makes_the_record_stale_with_the_source_reason(self):
        (self.root / "src/calc.py").write_text((self.root / "src/calc.py").read_text() + "\n# changed\n")
        answer = self.read()
        self.assertEqual((answer[0], answer[2]), ("stale", ["the source changed since"]))

    def test_a_changed_check_command_makes_the_record_stale_with_the_setup_reason(self):
        self.configure('"--discover", "tests"]', '"--discover", "tests", "--jobs", "1"]')
        self.git("add", "-A")
        self.git("commit", "-qm", "same source files, another command")
        answer = self.read()
        self.assertEqual((answer[0], answer[2]), ("stale", ["the checks or the Java home changed since"]))

    def test_a_changed_java_home_makes_the_record_stale(self):
        os.environ["JAVA_HOME"] = "/opt/jdk-21"
        answer = self.read()
        self.assertEqual((answer[0], answer[2]), ("stale", ["the checks or the Java home changed since"]))
        self.check()
        self.assertEqual(self.read()[0], "current")
        os.environ["JAVA_HOME"] = "/opt/jdk-17"
        self.assertEqual(self.read()[0], "stale")

    def test_the_setup_does_not_depend_on_another_environment_variable(self):
        os.environ["SOME_OTHER_VARIABLE"] = "one"
        self.assertEqual(self.read()[0], "current")

    def test_a_file_that_is_not_json_reads_as_none(self):
        self.record_path.write_text("{not json")
        self.assertEqual(self.read()[0], "none")

    def test_a_record_of_version_2_reads_as_none(self):
        self.record_path.write_text(json.dumps({**self.record(), "version": 2}))
        self.assertEqual(self.read()[0], "none")

    def test_a_record_with_a_part_missing_reads_as_none(self):
        record = self.record()
        del record["source"]
        self.record_path.write_text(json.dumps(record))
        self.assertEqual(self.read()[0], "none")

    def test_a_symbolic_link_reads_as_none(self):
        original = self.record_path.read_text()
        real = self.record_path.parent / "elsewhere.json"
        real.write_text(original)
        self.record_path.unlink()
        self.record_path.symlink_to(real)
        self.assertEqual(self.read()[0], "none")

    def test_no_record_reads_as_none(self):
        self.record_path.unlink()
        answer = self.read()
        self.assertEqual((answer[0], len(answer)), ("none", 2))


class DoctorLineTest(Readiness):
    def doctor(self):
        _, output, errors = self.command("doctor")
        return next((line for line in (output + errors).splitlines() if line.startswith("  Checks ")), None), output

    def test_doctor_prints_each_of_the_four_lines(self):
        line, output = self.doctor()
        self.assertEqual(line, "  Checks   never run here", output)
        self.assertIn(line + f"\n    {cli()} check", output)
        self.check()
        line, _ = self.doctor()
        self.assertRegex(line, r"^  Checks   passed on this source, (less than a minute|\d+ min) ago$")
        (self.root / "src/calc.py").write_text((self.root / "src/calc.py").read_text() + "\n# changed\n")
        line, output = self.doctor()
        self.assertEqual(line, "  Checks   last run on another source or setup")
        self.assertIn(line + f"\n    {cli()} check", output)
        self.git("checkout", "--", "src/calc.py")
        record = self.record()
        record["passed"] = False
        self.record_path.write_text(json.dumps(record))
        line, output = self.doctor()
        self.assertRegex(line, r"^  Checks   failed on this source, .+ ago$")
        self.assertIn(line + f"\n    {cli()} check", output)

    def test_the_line_comes_under_the_build_tools_and_the_verdict_does_not_change(self):
        first_code, first, _ = self.command("doctor")
        self.check()
        code, second, _ = self.command("doctor")
        self.assertEqual(code, first_code)
        lines = second.splitlines()
        self.assertLess(next(i for i, line in enumerate(lines) if line.startswith("Build checks")),
                        next(i for i, line in enumerate(lines) if line.startswith("  Checks ")))
        self.assertLess(next(i for i, line in enumerate(lines) if line.startswith("  Checks ")),
                        next(i for i, line in enumerate(lines) if line.startswith("Recommended")))

    def test_doctor_json_is_not_changed_and_a_repository_without_checks_has_no_line(self):
        _, output, _ = self.command("doctor", "--json")
        self.assertNotIn("readiness", output)
        cfg = load_config(self.settings)
        cfg["quality"]["checks"] = []
        self.assertIsNone(readiness.doctor_line(self.root, cfg, self.root / ".verrun/local"))

    def test_the_age_is_said_in_minutes(self):
        now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        ended = (now - timedelta(minutes=12)).isoformat()
        self.assertEqual(readiness.ago(ended, now), "12 min ago")
        self.assertEqual(readiness.ago((now - timedelta(seconds=5)).isoformat(), now), "less than a minute ago")
        self.assertEqual(readiness.ago((now - timedelta(hours=5)).isoformat(), now), "5 h ago")


class FetchWordingTest(unittest.TestCase):
    def item(self, argv):
        return {"name": "BUILD", "ran": True, "passed": False, "exit_code": 1, "seconds": 1.0, "jdk": None,
                "could_not_fetch": True, "printed_expected_output": None, "groups": [], "failures": [],
                "command": argv}

    def said(self, argv):
        return next(line for line in check.check_lines(self.item(argv)) if "could not fetch" in line)

    def test_a_gradle_check_says_the_build_and_a_maven_check_says_maven(self):
        self.assertTrue(self.said(["./gradlew", "build"]).strip().startswith("The build could not fetch an artifact"))
        self.assertTrue(self.said(["mvn", "verify"]).strip().startswith("Maven could not fetch an artifact"))
        self.assertTrue(self.said(["./mvnw", "-B", "verify"]).strip().startswith("Maven could not fetch an artifact"))
        self.assertTrue(self.said(["/opt/maven/bin/mvn", "verify"]).strip().startswith("Maven could not fetch"))
        self.assertIn("a task would stop here for you, not for a writer", self.said(["gradle", "test"]))


if __name__ == "__main__":
    unittest.main()
