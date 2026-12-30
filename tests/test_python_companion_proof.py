"""Both paths to GREEN must prove discovery of new companion tests, including on replay."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_green_method_proof as fixtures
from verrun.core import Blocked
from verrun.feature_evidence import PYTHON_PROOF


FIRST = "tests/test_added.py"
SECOND = "tests/other_test.py"
CASE = "import unittest\nclass Rate(unittest.TestCase):\n    def test_price(self): pass\n"


class PythonCompanionProofTest(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.GreenMethodProofTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture, self.flow = fixture, fixture.flow
        self.flow.task.update(test_files=[FIRST, SECOND], kind="refactor", verification="preserve")
        self.flow.data["edits"] = {fixtures.SOURCE: "value = 2\n", FIRST: CASE, SECOND: CASE}
        fixture.extra = [(FIRST, "test_price")]

    def test_missing_test_is_recorded_once_with_the_passed_build_and_no_checkpoint(self):
        with self.assertRaisesRegex(Blocked, r"other_test.py") as caught:
            self.fixture.check()
        self.assertEqual(caught.exception.code, "missing_evidence")
        gates = self.flow.data["gates"]
        self.assertEqual(sum(item["gate"] == "TEST INVENTORY" for item in gates), 1)
        self.assertFalse(gates[-1]["passed"])
        self.assertTrue(gates[-2]["passed"])
        self.assertNotIn("baseline_inventory", gates[-2])
        self.assertEqual(gates[-1]["candidate"], gates[-2]["candidate"])
        self.assertEqual(gates[-1]["evidence"], gates[-2]["evidence"])
        self.assertFalse(self.flow.data.get("quality_checkpoints"))

    def test_retry_after_a_missing_test_reuses_only_the_baseline(self):
        for attempt in (1, 2):
            with self.assertRaisesRegex(Blocked, r"other_test\.py") as caught:
                self.fixture.check()
            self.assertEqual(caught.exception.code, "missing_evidence")
            gates = self.flow.data["gates"]
            self.assertEqual(sum(item["gate"] == "TEST INVENTORY" for item in gates), attempt)
            self.assertFalse(gates[-1]["passed"])
            self.assertNotIn("baseline_inventory", gates[-2])
            self.assertFalse(self.flow.data.get("quality_checkpoints"))
        reused = self.flow.data.get("reused", [])
        self.assertEqual(reused.count("check:baseline-inventory"), 1)
        self.assertNotIn("check:green", reused)

    def test_preserve_requires_both_new_modules_and_reuses_only_the_proved_checkpoint(self):
        with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*other_test.py"):
            self.fixture.check()
        self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.fixture.extra.append((SECOND, "test_price"))
        self.fixture.check()
        saved, = self.flow.data["quality_checkpoints"].values()
        proof = self.flow.state.directory / saved["records"][0]["evidence"] / PYTHON_PROOF
        self.assertTrue(proof.is_file())
        self.fixture.extra.clear()
        self.fixture.check()
        proof.unlink()
        with self.assertRaisesRegex(Blocked, "manifest is incomplete"):
            self.fixture.check()

    def test_after_red_one_test_file_cannot_cover_another_with_the_same_method(self):
        self.flow.task.update(kind="feature", verification="red", red_suite="test_added")
        with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*other_test.py"):
            self.fixture.check()
        self.fixture.extra.append((SECOND, "test_price"))
        self.fixture.check()

    def test_a_test_inherited_from_a_new_support_module_needs_a_result_after_red_and_in_preserve(self):
        helper, others = "tests/support.py", self.flow.data["edits"]
        inherited = {
            helper: "class Shared:\n    def test_tax(self): self.fail('never runs')\n",
            SECOND: "import unittest\nfrom tests.support import Shared\nclass Rate(Shared, unittest.TestCase): pass\n"}
        self.flow.task["test_files"].append(helper)
        del others[SECOND]
        for change in ({}, dict(kind="feature", verification="red", red_suite="test_added")):
            self.flow.task.update(change)
            with self.subTest(verification=self.flow.task["verification"]):
                self.flow.data["edits"], self.fixture.extra = others, [(FIRST, "test_price")]
                self.fixture.check()
                saved = list(self.flow.data["quality_checkpoints"].values())[-1]["records"]
                self.flow.data["edits"] = others | inherited
                with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*other_test.py"):
                    self.flow.check_feature_tests(saved, self.flow.state.directory / saved[0]["evidence"])
                with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*other_test.py"):
                    self.fixture.check()
                self.fixture.extra.append((SECOND, "test_tax"))
                self.fixture.check()

    def test_support_modules_and_fixtures_do_not_need_a_result(self):
        helper = "tests/support.py"
        self.flow.task["test_files"].append(helper)
        self.flow.data["edits"][helper] = "def test_amount(): return 42\n"
        self.flow.data["edits"][SECOND] = "import pytest\n@pytest.fixture\ndef test_price(): return 2\n"
        self.fixture.check()

    def test_extra_checks_are_limited_to_new_test_modules_with_reports(self):
        self.flow.data["refinement"] = {"test_updates": [fixtures.UPDATE]}
        self.flow.data["edits"][fixtures.TEST] = fixtures.OLD + fixtures.ADDED
        self.flow.task["test_files"].append(fixtures.TEST)
        self.flow.data["baseline"]["manifest"][SECOND] = {"kind": "M"}
        self.assertEqual(self.flow.python_proof_inputs(), ({FIRST: CASE, SECOND: CASE}, ()))
        self.flow.cfg["quality"]["checks"][0].pop("reports")
        self.assertIsNone(self.flow.python_proof_inputs())
