"""verrun check runs the project's build checks on the working tree, with no model and no task.

The repository is the fixture in fixtures/python-project. Every process is real: Git, python3 and the engine's
unittest runner. A provider that was built or started would fail the test that sees it.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import check
from verrun import main as app

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
REPORT = '<testsuite name="extra.Suite" tests="1" failures="0" errors="0" skipped="0"><testcase name="t"/></testsuite>'
FAILING = '\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "sum")\n'


def extra_check(name, code):
    """A second configured check: a line of Python that writes its own passing report in the build folder."""
    program = ("import pathlib; pathlib.Path('build').mkdir(exist_ok=True); "
               f"pathlib.Path('build/{name.lower()}.xml').write_text({REPORT!r}); " + code)
    return (f'\n[[quality.checks]]\nname = "{name}"\nargv = ["python3", "-B", "-c", {json.dumps(program)}]\n'
            f'reports = {{ extra = "build/{name.lower()}.xml" }}\n')


class Check(unittest.TestCase):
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

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def configure(self, old, new):
        text = self.settings.read_text()
        self.assertIn(old, text)
        self.settings.write_text(text.replace(old, new))

    def add_check(self, name, code):
        self.configure("\n[workspace]", extra_check(name, code) + "\n[workspace]")

    def check(self, *flags):
        """The command as a person runs it. No provider may be built or started, and nothing may be asked."""
        out, err = StringIO(), StringIO()
        never = AssertionError("verrun check called a provider or asked for an answer")
        with patch("verrun.main.Providers", side_effect=never), patch("verrun.providers.Providers.invoke", side_effect=never), \
                patch("verrun.main.terminal_confirm", side_effect=never), \
                patch("verrun.main.model_confirm", side_effect=never), \
                patch("verrun.main.terminal_answer", side_effect=never), redirect_stdout(out), redirect_stderr(err):
            code = app.main(["check", *flags], self.root)
        return code, out.getvalue(), err.getvalue()

    def local(self):
        return sorted(path.relative_to(self.root / ".verrun/local").as_posix()
                      for path in (self.root / ".verrun/local").rglob("*") if path.is_file())


class PassingTest(Check):
    def test_the_checks_pass_on_the_tree_and_no_task_or_evidence_of_one_is_made(self):
        before = self.git("status", "--short", "--ignored")
        code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        for part in ("no model call, no task, no RED or GREEN evidence", "4 files copied",
                     "UNITTEST  passed · exit 0 · ", "tests: 2 tests · 0 failed · 0 skipped · 1 report file",
                     "suites: test_calc", "Written outside build_directories: none",
                     "Source files changed by a check: none", "RED\n  not tried", "Result: PASSED"):
            self.assertIn(part, output)
        self.assertEqual(self.local(), ["check/logs/UNITTEST-tests/tests.xml", "check/logs/UNITTEST.stderr.log",
                                        "check/logs/UNITTEST.stdout.log"],
                         "one folder of logs: no task folder, no state and no workspace left behind")
        self.assertFalse((self.root / "build").exists(), "the checks ran in a copy, not in the working tree")
        self.assertEqual(self.git("status", "--short"), "", "the working tree is as it was")
        self.assertEqual((before, self.git("status", "--short", "--ignored")), ("", "!! .verrun/local/"),
                         "the only new thing is the ignored local folder")
        self.assertEqual(self.git("ls-files", "--", ".verrun/backlog"), "", "no task was registered")

    def test_a_second_run_replaces_the_logs_of_the_first(self):
        self.check()
        first = self.local()
        self.check()
        self.assertEqual(self.local(), first, "the logs do not grow with every run")

    def test_json_is_one_document_and_the_lines_of_a_running_check_go_to_standard_error(self):
        code, output, errors = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["passed"], found["source_problem"], found["stopped"]), (0, True, None, None))
        unittest_check, = found["checks"]
        self.assertEqual((unittest_check["name"], unittest_check["ran"], unittest_check["passed"],
                          unittest_check["exit_code"]), ("UNITTEST", True, True, 0))
        group, = unittest_check["groups"]
        self.assertEqual((group["label"], group["pattern"], group["files"], group["tests"], group["failures"],
                          group["skipped"], group["suites"], group["problem"]),
                         ("tests", "build/tests.xml", ["tests.xml"], 2, 0, 0, ["test_calc"], None))
        self.assertEqual((found["changed_source_files"], found["written_outside_build_directories"]), ([], []))
        self.assertIn("not tried", found["red"])
        self.assertIn("[UNITTEST] Exit 0", errors)

    def test_the_tree_is_checked_as_it_stands_with_what_is_not_committed(self):
        path = self.root / "tests/test_calc.py"
        path.write_text(path.read_text().replace("    def test_double(self):", FAILING.lstrip("\n")
                                                 + "\n    def test_double(self):", 1))
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        for part in ("UNITTEST  FAILED · exit 1 · ", "tests: 3 tests · 1 failed · 0 skipped · 1 report file",
                     "failed: test_calc · ", "test_adds", "AssertionError", "Result: FAILED"):
            self.assertIn(part, output)


class NotPassingTest(Check):
    def test_a_report_pattern_that_matches_no_file_is_said_in_plain_words(self):
        self.configure('reports = { tests = "build/tests.xml" }', 'reports = { tests = "build/junit/*.xml" }')
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("UNITTEST  FAILED · exit 0 · ", output)
        self.assertIn("tests: no report matched build/junit/*.xml", output)
        self.assertIn("Result: FAILED", output)

    def test_reports_that_ran_no_test_are_said_in_plain_words(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "T-tests").mkdir()
            (Path(folder) / "T-tests/tests.xml").write_text('<testsuite name="empty" tests="0" failures="0" errors="0"/>')
            found = check.group({"name": "T", "reports": {"tests": "build/tests.xml"}}, "tests",
                                dict(tests=0, failures=0, errors=0, skipped=0), Path(folder))
        self.assertEqual((found["problem"], found["suites"]), ("the reports ran no test", ["empty"]))
        item = {"name": "T", "ran": True, "passed": False, "exit_code": 0, "seconds": 1.0, "jdk": None,
                "could_not_fetch": False, "printed_expected_output": None, "groups": [found], "failures": []}
        self.assertIn("    tests: the reports ran no test (0 tests · 0 failed · 0 skipped · 1 report file)",
                      check.check_lines(item))

    def test_a_file_written_outside_the_build_folders_is_named(self):
        self.add_check("STRAY", "pathlib.Path('notes').mkdir(); pathlib.Path('notes/stray.txt').write_text('x')")
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("STRAY  passed · exit 0 · ", output)
        self.assertIn("Written outside build_directories: notes/stray.txt", output)
        self.assertIn("Result: FAILED", output)
        self.assertFalse((self.root / "notes").exists(), "it was written in the copy")

    def test_a_source_file_a_check_changed_is_named(self):
        self.add_check("FORMAT", "pathlib.Path('README.md').write_text('rewritten')")
        code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["passed"], found["changed_source_files"]), (1, False, ["README.md"]))
        self.assertNotEqual((self.root / "README.md").read_text(), "rewritten", "it was changed in the copy")

    def test_a_check_that_another_failed_before_is_shown_as_not_run(self):
        self.add_check("LATER", "pass")
        self.configure('"--discover", "tests"]', '"--discover", "no-such-folder"]')
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("UNITTEST  FAILED · exit ", output)
        self.assertIn("LATER  not run · UNITTEST failed first", output)

    def test_a_source_file_inside_a_build_folder_is_said_first_and_no_check_runs(self):
        self.configure('build_directories = ["build", "__pycache__"]',
                       'build_directories = ["build", "__pycache__", "generated"]')
        extra = self.root / "src/generated/tables.py"
        extra.parent.mkdir()
        extra.write_text("x = 1\n")
        code, output, errors = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("NOT USABLE · A source file is inside a folder listed in build_directories: "
                      "src/generated/tables.py has generated in its path", output)
        self.assertIn("Result: FAILED · no check was run", output)
        self.assertNotIn("[UNITTEST]", output + errors)
        self.assertFalse((self.root / ".verrun/local").exists(), "nothing was copied or run")


if __name__ == "__main__":
    unittest.main()
