"""The same class and method obligations apply to a build and to its saved evidence."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import green_requirements, workflow_verification
from verrun.class_evidence import RequiredClass
from verrun.core import Blocked
from verrun.quality import needs_new_test_method


class GreenRequirementsTest(unittest.TestCase):
    def test_explicit_and_inferred_classes_share_the_same_inputs_without_changing_them(self):
        root = "cart/src/test/java"
        first, second = (f"{root}/shop/{name}Test.java" for name in ("Price", "Tax"))
        task = {"kind": "feature", "verification": "green", "test_files": [first, second]}
        pattern = "{module}/target/test-reports/*.xml"
        options = {
            "red": {"reports": pattern}, "build_directories": ["target"], "require_all_java_versions": False,
            "checks": [{"name": "CHECK", "reports": {"unit": pattern.format(module="cart")}},
                       {"name": "OPTION", "java": 17, "reports": {"unit": pattern.format(module="cart")}}],
            "test_classes": [{"root": root, "module": "cart", "suffixes": ["PriceTest.java"],
                              "check": "CHECK", "report": "unit"}],
        }
        manifest = {first: {"kind": "F"}, second: {"kind": "M"}}
        edits = {first: "package shop; class PriceTest { @Test void price() {} }",
                 second: "package shop; class TaxTest { @Test void tax() {} }"}
        records = [{"gate": "OPTION", "passed": True, "missing": True}]
        inputs = (options, task, manifest, edits, {first}, records)
        before = deepcopy(inputs)
        expected = {RequiredClass(first, "CHECK-unit", "cart", "shop.PriceTest"),
                    RequiredClass(second, "CHECK-unit", "cart", "shop.TaxTest")}
        self.assertEqual(green_requirements.required_classes(*inputs), expected)
        self.assertEqual(green_requirements.required_classes(*deepcopy(inputs)), expected)
        self.assertEqual(inputs, before)
        expected.add(RequiredClass(second, "OPTION-unit", "cart", "shop.TaxTest"))
        self.assertEqual(green_requirements.required_classes(options, task, manifest, edits, {first}, []), expected)

    def test_method_scope_distinguishes_writer_additions_from_approved_replacements(self):
        first, second = "tests/test_price.py", "tests/test_tax.py"
        task = {"kind": "bug", "verification": "green", "test_files": [first, second]}
        manifest = {first: {"kind": "F"}, second: {"kind": "F"}}
        self.assertIsNone(green_requirements.new_method_scope(task, manifest, {}, needs_new_test_method))
        additions = {second: "def test_tax(): pass"}
        scope = green_requirements.new_method_scope(task, manifest, additions, needs_new_test_method)
        self.assertEqual(scope, {**task, "test_files": [second]})
        self.assertEqual(task["test_files"], [first, second])
        self.assertEqual(green_requirements.new_method_scope(task, {}, {}, needs_new_test_method), task)

    def test_workflow_still_uses_its_configured_method_check(self):
        flow = workflow_verification.Verification()
        flow.task = {"kind": "bug", "verification": "green", "test_files": ["tests/test_tax.py"]}
        flow.data = {"baseline": {"manifest": {}}}
        flow.green_test_additions = lambda: {}
        with patch.object(workflow_verification, "needs_new_test_method", return_value=False) as check:
            self.assertIsNone(flow.new_method_scope())
        check.assert_called_once_with(flow.task, {}, {})

    def test_method_evidence_uses_the_first_inventory_and_needs_a_positive_integer(self):
        for count in (None, False, True, 0, -1, "1", 1.0):
            records = [{"gate": "DIFF"}, {"baseline_inventory": {"new_test_methods": count}},
                       {"baseline_inventory": {"new_test_methods": 1}}]
            with self.subTest(count=count), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                green_requirements.require_method_count(records)
        green_requirements.require_method_count([{"gate": "DIFF"}, {"baseline_inventory": {"new_test_methods": 1}}])
