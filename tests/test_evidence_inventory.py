"""No command or provider required to compare test inventory evidence."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.evidence.junit import JUnitParser
from verrun.core import Blocked
from verrun.quality import Quality, needs_new_test_method, new_test_methods
from verrun.evidence.inventory import MethodId, Reduction, compare, inventory


def cases(*names, classname="shop.CalcTest", module="shop"):
    xml = '<testsuite name="suite" tests="%d" failures="0" errors="0">' % len(names)
    xml += ''.join(f'<testcase classname="{classname}" name="{name}"/>' for name in names)
    return JUnitParser().parse((xml + '</testsuite>').encode(), module=module).suites


class InventoryTest(unittest.TestCase):
    def test_new_file_gate_only_applies_to_green_only_features_with_a_new_test_file(self):
        task = dict(kind="feature", verification="green", test_files=["tests/a.py"])
        self.assertTrue(needs_new_test_method(task, {}))
        self.assertFalse(needs_new_test_method(task, {"tests/a.py": {}}))
        for change in (dict(kind="docs"), dict(verification="red"), dict(test_files=[])):
            self.assertFalse(needs_new_test_method({**task, **change}, {}))

    def test_new_jvm_method_must_belong_to_the_approved_class_and_module(self):
        task = dict(red_selector_kind="jvm_class", test_files=["shop/src/test/java/CalcTest.java"])
        baseline = {"unit": inventory(cases("existing"))}
        current = {**baseline, "repeat": inventory(cases("existing")),
                   "wrong-class": inventory(cases("different", classname="shop.OtherTest")),
                   "wrong-module": inventory(cases("different", module="billing"))}
        self.assertEqual(new_test_methods(task, baseline, current), 0)
        current["new"] = inventory(cases("added[1]", "added[2]", classname="shop.CalcTest$Nested"))
        self.assertEqual(new_test_methods(task, baseline, current), 1)

    def test_unicode_identifiers_share_invocations_but_display_names_stay_exact(self):
        methods = inventory(cases("øvreGrense(int)[1]", "øvreGrense(int)[2]", "$base()", "sone + 1()"))
        self.assertEqual({identity.method: n for identity, n in methods.items()},
                         {"øvreGrense": 2, "$base": 1, "sone + 1()": 1})

    def test_one_removed_method_is_not_hidden_by_new_tests(self):
        previous = inventory(cases("first", "second"))
        current = inventory(cases("first", "new"))
        self.assertEqual(compare(previous, current).missing,
                         (Reduction(MethodId("shop", "shop.CalcTest", "second"), 1, 0),))

    def test_removed_class_cannot_be_replaced_by_same_method_in_other_class(self):
        previous = inventory(cases("first", "second"))
        current = inventory(cases("first", "second", classname="shop.DifferentTest"))
        self.assertEqual(len(compare(previous, current).missing), 2)

    def test_parameter_count_reduction_is_distinct_from_whole_method_loss(self):
        previous = inventory(cases("test_foo[1]", "test_foo[2]", "other()"))
        current = inventory(cases("test_foo[3]", "other()"))
        difference = compare(previous, current)
        self.assertEqual(difference.missing, ())
        self.assertEqual(difference.reduced,
                         (Reduction(MethodId("shop", "shop.CalcTest", "test_foo"), 2, 1),))

    def test_quality_gate_blocks_a_consistent_report_that_lost_an_entire_method(self):
        quality = Quality({"quality": {}})
        quality.inventories["GREEN-tests"] = inventory(cases("keeps", "new"))
        baseline = {"GREEN-tests": inventory(cases("keeps", "removed"))}
        with self.assertRaisesRegex(Blocked, "lost methods.*removed") as lost:
            quality.compare_baseline_inventory(baseline)
        self.assertEqual(lost.exception.code, "missing_evidence")

    def test_quality_gate_reports_reduced_multiplicity_without_claiming_it_is_missing(self):
        quality = Quality({"quality": {}})
        quality.inventories["GREEN-tests"] = inventory(cases("param[2]"))
        baseline = {"GREEN-tests": inventory(cases("param[1]", "param[2]"))}
        self.assertEqual(quality.compare_baseline_inventory(baseline),
                         [{"group": "GREEN-tests", "identity": {"module": "shop", "owner": "shop.CalcTest",
                                                                "method": "param"},
                           "baseline": 2, "candidate": 1}])

    def test_unittest_subtests_share_origin_but_are_counted_individually(self):
        xml = (b'<testsuite name="test_calc" tests="2" failures="0" errors="0">'
               b'<testcase name="method (a=1)" origin="tests/test_calc.py::C.method"/>'
               b'<testcase name="method (a=2)" origin="tests/test_calc.py::C.method"/></testsuite>')
        report = JUnitParser().parse(xml)
        self.assertEqual(inventory(report.suites), {MethodId("", "tests/test_calc.py", "C.method"): 2})


if __name__ == "__main__":
    unittest.main()
