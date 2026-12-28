"""An approved change in a single-test suite must prove that exact test passed before."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_approved_test_diff_before_red as shipping
import test_python_project
from verrun.verification import single_red


class SingleRed(test_python_project.PythonProject):
    def setUp(self):
        super().setUp()
        # Move the passing guard to another file. RED now selects only the changed test.
        tests, guard = shipping.TESTS.split("    def test_a_configured_limit_is_kept")
        (self.root / shipping.SHIPPING).write_text(shipping.SOURCE)
        (self.root / shipping.SHIPPING_TEST).write_text(tests.rstrip() + "\n")
        (self.root / "tests/test_configured.py").write_text(
            "import unittest\nfrom shipping import shipping\n\nclass Guard(unittest.TestCase):\n"
            "    def test_a_configured_limit_is_kept" + guard)
        self.git("add", "-A")
        self.git("commit", "-qm", "Separate shipping tests")
        self.models = shipping.ShippingModels()

    def run_shipping(self):
        self.ok("new", "feature", "Free shipping starts at NOK 600 instead of NOK 500")
        self.ok("refine", "F001")
        return self.cli("run", "F001")

    def test_one_verified_change_with_guard_in_another_file(self):
        code, output = self.run_shipping()
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        red, green = self.records[0], self.records[-1]
        self.assertEqual((red["tests"], red["failures"], red["passed"]), (1, 1, True))
        self.assertEqual(red["original_test"]["identity"], red["red_tests"][0])
        self.assertEqual(red["original_test"]["identity"]["name"], "test_the_default_limit")
        self.assertEqual((green["tests"], green["accepted_red"], green["negative_red"]["accepted"]), (4, 1, 1))
        self.assertEqual(self.models.stages.count("tests"), 1)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(any("original-test/red-xml/" in name
                            for check in self.state()["quality_checkpoints"].values() for name in check["evidence"]))

    def test_failing_original_is_not_a_witness(self):
        # 499 also shipped free before the change. The proposed expectation still fails at 500.
        (self.root / shipping.SHIPPING).write_text(shipping.SOURCE.replace("FREE_FROM = 500", "FREE_FROM = 499"))
        self.git("commit", "-qam", "Unrelated baseline failure")
        code, output = self.run_shipping()
        self.assertIn("same single test to pass", output)
        self.assertNotEqual(code, 0)
        self.assertNotIn("implement", self.models.stages)
        self.assertNotIn("red_tests", self.state())
        self.assertTrue(self.records and not self.records[0]["passed"])

    def test_an_incorrect_implementation_still_cannot_pass(self):
        self.models.fix = "FREE_FROM = 499\n"
        code, _ = self.run_shipping()
        self.assertNotEqual(code, 0)
        self.assertTrue(self.records[0]["passed"])
        self.assertTrue(any(record["gate"] == "UNITTEST" and not record["passed"] for record in self.records))
        self.assertNotIn("final-review", self.models.stages)


class SingleRedEvidence(unittest.TestCase):
    def test_require_a_unique_identity_and_a_matching_pass(self):
        identity = dict(suite="Shipping", name="limit", module="shop", **{"class": "ShippingTest"})
        passing = [(identity, "passed")]
        check = dict(exit_code=0, tests=1, failures=0, errors=0, skipped=0)
        self.assertTrue(single_red.original_passed(identity, [check], passing))
        for other in ([], passing * 2, [(identity, "failure")], [(dict(identity, module="other"), "passed")],
                      [(dict(identity, name="other"), "passed")]):
            self.assertFalse(single_red.original_passed(identity, [check], other))
        for key in ("tests", "errors", "skipped", "failures", "exit_code", "environment_failure", "missing"):
            with self.subTest(key=key):
                self.assertFalse(single_red.original_passed(identity, [{**check, key: 2}], passing))

    def test_only_one_typed_assertion_in_a_supported_test_file_is_eligible(self):
        case = dict(suite="ShippingTest", name="limit")
        for suffix, kind in (("py", "AssertionError"), ("kt", "org.opentest4j.AssertionFailedError"),
                             ("java", "java.lang.AssertionError")):
            update = {"path": "tests/ShippingTest." + suffix}
            task, failures, cases = {"test_updates": [update]}, [{"type": kind}], [(case, "failure")]
            self.assertEqual(single_red.candidate(task, failures, cases), case)
            self.assertIsNone(single_red.candidate(task, [{"type": "RuntimeError"}], cases))
            self.assertIsNone(single_red.candidate(task, failures, cases * 2))
            self.assertIsNone(single_red.candidate(task, failures, [(case, "error")]))
            self.assertIsNone(single_red.candidate({"test_updates": [update, update]}, failures, cases))
            self.assertIsNone(single_red.candidate({}, failures, cases))

    def test_a_missing_companion_does_not_qualify_for_single_test_replay(self):
        identity = dict(suite="Shipping", name="limit")
        ordinary = dict(tests=2, red_tests=[identity])
        self.assertFalse(single_red.proved(identity, [ordinary]))
        self.assertFalse(single_red.proved(identity, [dict(ordinary, tests=1)]))
        proof = dict(ordinary, tests=1, original_test={"identity": identity, "evidence": "original-test"})
        self.assertTrue(single_red.proved(identity, [proof]))
        self.assertFalse(single_red.proved(dict(identity, name="other"), [proof]))
