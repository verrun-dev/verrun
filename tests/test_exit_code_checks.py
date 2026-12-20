"""A check without reports passes on its exit code: a linter, a formatter in check mode, a validation of settings.

Such a command counts no tests, so its record holds no count and the summary of a GREEN says so in plain words.
A check that has reports is held to them exactly as before. The project is the fixture in fixtures/python-project,
every process is real, and the models are the fakes of test_python_project.py.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_check
import test_classification
import test_python_project as project
import test_quality_checks as contract
from verrun.core import Blocked, VerrunError, load_config, quality_checks
from verrun.intake import validate_scope
from verrun.workflow import Workflow

LINT = {"name": "LINT", "argv": ["python3", "-B", "-c", "pass"]}


def lint(code, more=""):
    """A configured check that leaves no report: a line of Python, and the settings lines that follow it."""
    return f'\n[[quality.checks]]\nname = "LINT"\nargv = ["python3", "-B", "-c", {json.dumps(code)}]\n{more}'


class SettingsTest(unittest.TestCase):
    def test_a_check_may_leave_reports_out_beside_one_that_has_them_or_alone(self):
        quality = contract.python_project()
        quality["checks"].append(dict(LINT))
        self.assertEqual([check["name"] for check in quality_checks(quality)], ["TESTS", "LINT"])
        quality["checks"] = [dict(LINT)]
        self.assertEqual([check["name"] for check in quality_checks(quality)], ["LINT"])

    def test_reports_that_are_named_must_still_say_where_they_are(self):
        for reports in ({}, "build/tests.xml", None):
            quality = contract.python_project()
            quality["checks"].append({**LINT, "reports": reports})
            with self.subTest(reports=reports), self.assertRaisesRegex(VerrunError, "LINT: reports names each group"):
                quality_checks(quality)

    def test_name_and_argv_are_still_required_and_an_unknown_setting_is_refused(self):
        for change in (lambda check: check.pop("argv"), lambda check: check.pop("name"),
                       lambda check: check.update(shell=True)):
            quality = contract.python_project()
            check = dict(LINT)
            change(check)
            quality["checks"].append(check)
            with self.subTest(check=check), self.assertRaisesRegex(VerrunError, "A check has name and argv"):
                quality_checks(quality)


class CheckCommandTest(test_check.Check):
    """verrun check on the working tree: the same Quality a GREEN uses, with no model and no task."""

    def add_lint(self, code, more=""):
        self.configure("\n[workspace]", lint(code, more) + "\n[workspace]")

    def test_exit_code_0_passes_and_the_output_says_that_no_report_was_asked_for(self):
        self.add_lint("print('clean')")
        code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        for part in ("UNITTEST  ✓ passed · exit 0 · ", "tests: 2 tests · 0 failed · 0 skipped · 1 report file",
                     "LINT  ✓ passed · exit 0 · ", "    no test report asked for: the exit code decides",
                     "✓ Check passed · 2 tests"):
            self.assertIn(part, output)

    def test_another_exit_code_fails_the_check(self):
        self.add_lint("import sys; print('calc.py:1: unused name'); sys.exit(3)")
        code, output, _ = self.check()
        self.assertNotEqual(code, 0, output)
        for part in ("LINT  ✗ FAILED · exit 3 · ", "✗ Check failed"):
            self.assertIn(part, output)

    def test_a_text_the_check_must_print_is_still_required(self):
        self.add_lint("print('3 files checked')", 'output = ["0 problems"]\n')
        code, output, _ = self.check()
        self.assertNotEqual(code, 0, output)
        for part in ("LINT  ✗ FAILED · exit 0 · ", "the command did not print the text its output setting requires"):
            self.assertIn(part, output)

    def test_it_may_write_only_in_a_build_folder_like_any_check(self):
        self.add_lint("import pathlib; pathlib.Path('lint-cache.txt').write_text('x')")
        code, output, _ = self.check()
        self.assertNotEqual(code, 0, output)
        self.assertIn("lint-cache.txt", output)
        self.assertIn("✗ Check failed", output)


class EvidenceTest(unittest.TestCase):
    """The summary of a passed GREEN, which the final reviewers and the owner read."""

    CHECKS = [dict(LINT), {"name": "TESTS", "argv": ["python3", "-m", "unittest"], "reports": {"tests": "build/t.xml"}},
              {**LINT, "name": "FORMAT", "output": ["0 files would change"]}]

    def line(self, record):
        return Workflow.gate_line(SimpleNamespace(cfg={"quality": {"checks": self.CHECKS}}), record, True)

    def passed(self, gate="LINT", **changes):
        return {"gate": gate, "passed": True, "exit_code": 0, "reports": {}, "failures": 0, "errors": 0,
                "skipped": 0, "failure_details": [], **changes}

    def test_the_line_says_that_the_exit_code_decided(self):
        self.assertEqual(self.line(self.passed()), "LINT · passed · exit code 0, no test report asked for")
        self.assertEqual(self.line(self.passed("FORMAT", expected_output=True)),
                         "FORMAT · passed · exit code 0, no test report asked for")

    def test_a_passed_record_that_does_not_prove_its_check_is_refused(self):
        counted = {"gate": "LINT", "passed": True, "exit_code": 0, "tests": 4, "reports": {"tests": {"tests": 4}}}
        for name, record in (("another exit code", self.passed(exit_code=1)),
                             ("no exit code", {k: v for k, v in self.passed().items() if k != "exit_code"}),
                             ("a failure counted", self.passed(failures=1)),
                             ("the required text missing", self.passed("FORMAT", expected_output=False)),
                             ("no record of the required text", self.passed("FORMAT")),
                             ("no counts where the check has reports", self.passed("TESTS")),
                             ("counts where the check has no reports", counted)):
            with self.subTest(name), self.assertRaisesRegex(Blocked, "passed with missing or contradicting evidence"):
                self.line(record)


class WholeFlowTest(project.PythonProject):
    """A task from a sentence to a local commit, with a check that reports no tests beside the one that does."""

    def configure(self, code):
        settings = self.root / ".verrun/verrun.toml"
        settings.write_text(settings.read_text().replace("\n[workspace]", lint(code) + "\n[workspace]"))
        self.git("commit", "-qam", "a check that leaves no report")
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")

    def test_the_task_completes_and_the_final_reviewer_reads_both_checks(self):
        self.configure("print('clean')")
        output = self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", output)
        self.assertEqual([gate for gate in self.gates() if not gate[0].startswith("DIFF-")],
                         [("TEST-RED", True), ("UNITTEST", True), ("LINT", True)])
        counted, uncounted = self.records[-2], self.records[-1]
        self.assertEqual((counted["tests"], counted["accepted_red"]), (3, 1), "the RED test is found where tests ran")
        self.assertEqual((uncounted["exit_code"], uncounted["reports"], "tests" in uncounted), (0, {}, False))
        review = self.models.prompts["final-review"]
        self.assertIn("UNITTEST · passed · 3 tests, 0 failed", review)
        self.assertIn("LINT · passed · exit code 0, no test report asked for", review)
        self.assertIn("Committed ", self.ok("commit", "F001"))

    def test_a_failure_on_the_candidate_alone_goes_to_the_writer_with_what_the_check_said(self):
        # The fix of the fake developer holds "a + b"; the approved source does not.
        self.configure("import sys, pathlib; found = 'a + b' in pathlib.Path('src/calc.py').read_text(); "
                       "print('src/calc.py:2: plus is not allowed here' * found); sys.exit(int(found))")
        code, output = self.cli("run", "F001")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.gates()[-1], ("LINT", False))
        self.assertEqual(self.models.stages[:4], ["refine", "tests", "implement", "correct"], output)
        self.assertIn("src/calc.py:2: plus is not allowed here", self.models.prompts["correct"])

    def test_a_failure_on_the_approved_source_too_stops_for_the_owner_before_any_correction(self):
        self.configure("import sys; print('src/calc.py:1: unused name'); sys.exit(1)")
        code, output = self.cli("run", "F001")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.state()["stage"], "BLOCKED")
        self.assertEqual(self.models.stages, ["refine", "tests", "implement"], "no writer was asked to correct it")
        for part in ("LINT also fails without this task's changes", "src/calc.py:1: unused name"):
            self.assertIn(part, self.state()["events"][-1]["note"])


class ScopeTest(unittest.TestCase):
    """Tests a task writes are only seen to run by a check that reports tests."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(project.FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.settings = self.root / ".verrun/verrun.toml"

    def validate(self, tests):
        cfg = load_config(self.settings, include_local=False)
        return validate_scope(self.root, cfg, test_classification.scope(tests, ["src/calc.py"]))

    def without_reports(self):
        text = self.settings.read_text()
        start = text.index("[[quality.checks]]")
        self.settings.write_text(text[:start] + lint("pass").lstrip("\n") + text[text.index("\n[workspace]"):])

    def test_a_project_whose_checks_report_no_tests_takes_no_test_files(self):
        self.validate(["tests/test_calc.py"])
        self.without_reports()
        with self.assertRaisesRegex(Blocked, "Test files need a check that reports tests"):
            self.validate(["tests/test_calc.py"])

    def test_a_task_without_test_files_is_accepted_there(self):
        self.without_reports()
        self.validate([])


if __name__ == "__main__":
    unittest.main()
