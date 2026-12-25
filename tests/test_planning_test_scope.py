"""Discovery suggests tests. Only refinement and approval can make them writable."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_test_updates import Fixture, PATH, PROD, UPDATE
from verrun.core import Blocked

OTHER = PATH.replace("/T.kt", "/Other.kt")
NEW = PATH.replace("/T.kt", "/New.kt")
REFERENCE = PATH.replace("/T.kt", "/Reference.kt")


class PlanningTestScope(Fixture):
    def test_discovery_highlights_existing_tests_without_granting_write_access(self):
        (self.root / OTHER).write_text("class Other\n")
        self.providers.detail = {}
        with patch("verrun.workflow.discovery", return_value=([PROD, OTHER, PATH], "fixture evidence")):
            self.assertIsNone(self.run_quietly(self.flow.refine))
        prompt = self.prompt("refine")
        self.assertIn("Suggested context paths:\n" + PROD, prompt)
        self.assertIn(f"Existing tests to inspect (unapproved):\n{OTHER}\n{PATH}", prompt)
        self.assertIn("one RED suite", prompt)
        self.assertEqual(self.flow.task["test_files"], [PATH])
        self.assertFalse(self.flow.test_updates())
        self.assertEqual(self.stages(), ["refine"])

    def test_refiner_knows_the_registered_kind_for_an_ambiguous_request(self):
        self.flow.task["kind"] = "refactor"
        self.assertIsNone(self.run_quietly(self.flow.refine))
        prompt = self.prompt("refine")
        self.assertIn("Registered task kind:\nrefactor", prompt)
        self.assertIn('verification = "preserve"', prompt)
        self.assertIn("before_red", prompt)
        self.assertIn("before_green", prompt)
        self.assertEqual(self.flow.test_updates(), [UPDATE])

    def test_plan_distinguishes_four_operations_and_keeps_exact_updates(self):
        for path in (REFERENCE, OTHER):
            (self.root / path).write_text("class Example\n")
        self.providers.detail.update(paths=[PROD, REFERENCE, PATH, OTHER], test_files=[PATH, OTHER, NEW])
        self.assertIsNone(self.planned())
        self.assertEqual(self.flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        plan = self.prompt("plan")
        for label, path in (("Read only", REFERENCE), ("add_tests", OTHER),
                            ("change_tests", PATH), ("create", NEW)):
            self.assertIn(f"{label}: {path}", plan.splitlines())
        self.assertIn("Name a required test for every requirement, acceptance criterion and new branch", plan)
        self.assertEqual(self.flow.data["approvals"]["baseline"]["binding"]["scope"]["test_updates"], [UPDATE])
        self.assertIn(UPDATE["before"], plan)
        self.assertIn(UPDATE["after"], plan)

    def test_read_only_test_still_blocks_an_out_of_scope_plan_before_review(self):
        (self.root / OTHER).write_text("class Other\n")
        self.providers.detail = {"paths": [PROD, OTHER]}
        self.providers.script = {"plan": [{"plan_files": [{"path": OTHER, "change": "add_tests"}]}]}
        error = self.planned()
        self.assertIsInstance(error, Blocked)
        self.assertIn(OTHER, str(error))
        self.assertEqual(self.stages(), ["refine", "plan"])
        self.assertIn("Read only: " + OTHER, self.prompt("plan").splitlines())

    def test_no_discovered_tests_or_writable_tests_for_documentation(self):
        self.flow.task["kind"] = "docs"
        self.providers.detail = dict(test_files=[], verification="green", red_suite=None,
                                     paths=[PROD], implementation_files=["README.md"])
        with patch("verrun.workflow.discovery", return_value=([PROD], "fixture evidence")):
            self.assertIsNone(self.run_quietly(self.flow.refine))
        self.assertNotIn("Existing tests to inspect", self.prompt("refine"))
        lines = self.flow.plan_files_context()["Plan files"].splitlines()
        for operation in ("Read only", "create", "add_tests", "change_tests"):
            self.assertIn(f"{operation}: none", lines)
