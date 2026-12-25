"""Contracts for the pure checks behind GREEN correction routing."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import build_profiles, corrections, green_failures, rules, workflow
from verrun.technologies import _jvm_diagnostics


class GreenFailuresTest(unittest.TestCase):
    def test_only_assertions_in_the_tasks_own_tests_can_be_disputed(self):
        task = {"test_files": ["src/test/java/p/CartTest.java"], "red_selector_kind": "jvm_class"}
        failure = {"suite": "p.CartTest", "test": "total", "type": "AssertionError"}
        other = {**failure, "type": "org.opentest4j.AssertionFailedError"}
        self.assertTrue(green_failures.own_assertions(task, [failure, other]))
        self.assertFalse(green_failures.own_assertions(task, []))
        for change in ({"suite": "p.OtherTest"}, {"type": "TypeError"}, {"type": ""}):
            with self.subTest(change=change):
                self.assertFalse(green_failures.own_assertions(task, [failure, {**other, **change}]))

    def test_signature_imports_and_guarded_compiler_checks(self):
        self.assertIs(workflow.failure_signature, green_failures.failure_signature)
        self.assertIs(corrections.failure_signature, green_failures.failure_signature)
        self.assertIs(corrections.has_test_syntax_error, build_profiles.has_test_syntax_error)
        guarded = rules.guarded_sources()
        for module in (build_profiles, _jvm_diagnostics):
            self.assertIn(Path(module.__file__).relative_to(rules.CONTROLLER).as_posix(), guarded)

    def test_complete_evidence_overrides_the_display_without_changing_saved_records(self):
        line = "[ERROR] Test.kt: (1, 10) Expecting ')'"
        records = [{"passed": True}, {"passed": False, "reason": "not run"},
                   {"passed": False, "command": ["./mvnw"], "exit_code": 1, "tests": 0,
                    "baseline": {"passed": True}, "diagnostics_complete": True,
                    "build_said": ["clipped"], "syntax_diagnostics": [line]}]
        original = deepcopy(records)
        record = green_failures.syntax_failure(records, "green")
        self.assertEqual(record["build_said"], [line])
        self.assertTrue(build_profiles.has_test_syntax_error(record, {"Test.kt": "fun f() = call("}))
        self.assertEqual(records, original)
        for route in ("red", "preserve", None):
            self.assertIsNone(green_failures.syntax_failure(records, route))

    def test_partial_or_ambiguous_failures_cannot_authorise_test_changes(self):
        record = {"passed": False, "exit_code": 1, "tests": 0, "baseline": {"passed": True},
                  "diagnostics_complete": True, "build_said": ["parser error"]}
        self.assertEqual(green_failures.syntax_failure([record], "green"), record)
        for change in ({"environment_failure": True}, {"failure_details": [{}]}, {"failures": 1},
                       {"errors": 1}, {"tests": 1}, {"baseline": {}}, {"diagnostics_complete": 1},
                       {"build_said": ["a"] * 5}, {"build_said": ["a" * 600]}):
            with self.subTest(change=change):
                self.assertIsNone(green_failures.syntax_failure([{**record, **change}], "green"))
        self.assertIsNone(green_failures.syntax_failure([record, record], "green"))
