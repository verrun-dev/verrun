"""One rule for which approved test file a reported test belongs to.

The rule was written in several versions: some accepted the file's name as any part of the suite's dotted name,
some compared the last part only, and none looked at the module of the report. A class of the same name in
another module, or a package named as the file, was then taken for the task's own test.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import copy
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_resilience as resilience
import test_verrun as legacy
from verrun.core import Blocked
from verrun.providers import ProcessResult
from verrun.quality import Quality, belongs, outside, red_file, red_file_new

CALC = "shop/src/test/kotlin/a/CalcTest.kt"


def failure(suite, module=None, test="adds"):
    return {"suite": suite, "test": test, "kind": "failure", "type": "AssertionError", "message": "expected 2",
            **({} if module is None else {"module": module})}


class OutsideTest(unittest.TestCase):
    def outside(self, path, *failures):
        return outside({"test_files": [path]}, list(failures))

    def own(self, path, item):
        self.assertEqual(self.outside(path, item), [], f"{item.get('suite')} in {item.get('module')!r} is the task's own")

    def not_own(self, path, item):
        self.assertEqual(self.outside(path, item), [item], f"{item.get('suite')} in {item.get('module')!r} is outside")

    def test_a_class_of_the_same_name_in_another_module_is_outside_the_task(self):
        self.not_own(CALC, failure("a.CalcTest", "billing"))

    def test_a_package_named_as_the_file_does_not_make_a_suite_the_tasks_own(self):
        self.not_own("shop/src/test/kotlin/demo.kt", failure("no.verrun.demo.OrderTest", "shop"))
        self.not_own("shop/src/test/kotlin/demo.kt", failure("no.verrun.demo.OrderTest"))

    def test_a_nested_class_in_the_tasks_own_file_is_the_tasks_own(self):
        self.own(CALC, failure("a.CalcTest$Inner", "shop"))
        self.own(CALC, failure("a.CalcTest$Inner$Deeper"))

    def test_a_package_named_as_another_module_does_not_move_the_suite_there(self):
        self.not_own(CALC, failure("com.x.billing.CalcTest", "billing"))
        self.own(CALC, failure("com.x.billing.CalcTest", "shop"))

    def test_the_module_must_be_the_folder_the_file_lies_in(self):
        self.own(CALC, failure("a.CalcTest", "shop"))
        self.not_own(CALC, failure("a.CalcTest", "sho"))
        self.not_own(CALC, failure("a.CalcTest", "shop-api"))

    def test_a_module_can_be_several_folders_deep(self):
        deep = "apps/shop/src/test/kotlin/a/CalcTest.kt"
        self.own(deep, failure("a.CalcTest", "apps/shop"))
        self.not_own(deep, failure("a.CalcTest", "apps/sho"))
        self.not_own(deep, failure("a.CalcTest", "apps/billing"))
        self.not_own(deep, failure("a.CalcTest", "shop"))

    def test_without_a_module_the_name_decides(self):
        # A failure saved by an earlier version has no module, and a report at the root has an empty one.
        for module in (None, ""):
            with self.subTest(module=module):
                self.own(CALC, failure("a.CalcTest", module))
                self.not_own(CALC, failure("a.OtherTest", module))

    def test_a_python_suite_belongs_to_its_file_at_the_root(self):
        self.own("tests/test_calc.py", failure("tests.test_calc", ""))
        self.own("tests/test_calc.py", failure("test_calc"))
        self.not_own("tests/test_calc.py", failure("tests.test_calc.extra", ""))

    def test_a_failure_without_a_suite_is_outside_and_raises_nothing(self):
        self.not_own(CALC, {"test": "adds", "kind": "error", "type": "", "message": ""})
        self.not_own(CALC, failure(None, "shop"))

    def test_only_the_failures_outside_are_returned(self):
        mine, other = failure("a.CalcTest", "shop"), failure("a.CalcTest", "billing")
        self.assertEqual(self.outside(CALC, mine, other), [other])


class BelongsTest(unittest.TestCase):
    def test_the_last_part_of_the_dotted_name_is_the_file_name(self):
        self.assertTrue(belongs("com.example.shop.dsl.DslTest", "shop-dsl/src/test/kotlin/DslTest.kt"))
        self.assertFalse(belongs("com.example.DslTest.Other", "shop-dsl/src/test/kotlin/DslTest.kt"))
        self.assertFalse(belongs("com.example.DslTestKt", "shop-dsl/src/test/kotlin/DslTest.kt"))

    def test_a_module_with_a_slash_at_its_end_is_the_same_module(self):
        self.assertTrue(belongs("a.CalcTest", CALC, "shop/"))


class RedFileTest(unittest.TestCase):
    FILES = ["shop/src/test/kotlin/demo.kt", "shop/src/test/kotlin/OrderTest.kt"]

    def test_a_package_part_with_the_files_name_does_not_hold_the_suite(self):
        self.assertEqual(red_file(self.FILES, "no.verrun.demo.OrderTest"), self.FILES[1])
        with self.assertRaisesRegex(Blocked, "exactly one approved test file that holds the suite"):
            red_file(self.FILES[:1], "no.verrun.demo.OrderTest")

    def test_the_file_whose_name_is_the_last_part_is_held_as_before(self):
        self.assertEqual(red_file(["tests/test_calc.py"], "tests.test_calc"), "tests/test_calc.py")
        self.assertEqual(red_file([legacy.TEST_PATH], "pkg.T"), legacy.TEST_PATH)

    def test_a_new_file_named_as_a_package_part_does_not_make_the_red_file_new(self):
        task = {"red_suite": "no.verrun.demo.OrderTest", "test_files": self.FILES}
        existing = {self.FILES[1]: {"kind": "F", "sha256": "0" * 64}}  # OrderTest.kt was there; demo.kt is new
        self.assertFalse(red_file_new(task, existing), "the suite is held by OrderTest.kt, which is not new")
        self.assertTrue(red_file_new(task, {}), "OrderTest.kt is new")
        self.assertFalse(red_file_new({**task, "test_files": self.FILES[:1]}, {}), "no file holds the suite")


class TwoModulesTest(unittest.TestCase):
    """A check on a project with two modules, with written report files and no build tool."""

    FAILED = ('<testsuite name="pkg.T" tests="2" failures="1" errors="0" skipped="0"><testcase name="kept"/>'
              '<testcase name="redaction"><failure type="org.opentest4j.AssertionFailedError" '
              'message="expected a">trace</failure></testcase></testsuite>')
    PASSED = '<testsuite name="pkg.U" tests="1" failures="0" errors="0" skipped="0"><testcase name="kept"/></testsuite>'

    def green(self, failing_module):
        config = copy.deepcopy(legacy.CFG)
        quality, built = Quality(config), []
        modules = config["quality"]["modules"]
        self.assertEqual(legacy.TEST_PATH.split("/")[0], modules[0], "fixture: the task's test file is in the first module")

        def process(argv, cwd, evidence, name, runtime=None, uses=()):
            if name == "MAVEN-JAVA-21":
                for module in modules:
                    path = cwd / module / "target/surefire-reports"
                    path.mkdir(parents=True, exist_ok=True)
                    (path / "TEST-suite.xml").write_text(self.FAILED if module == failing_module else self.PASSED)
            return ProcessResult(argv, int(name == "MAVEN-JAVA-21"), 0, "", ""), {"gate": name, "exit_code": 0}

        quality.baseline = lambda check, before, evidence, runtime: built.append(check["name"]) or {"passed": True}
        with tempfile.TemporaryDirectory() as folder, \
                patch("verrun.quality.java_runtimes", return_value={21: (Path("/fake"), "JDK21")}), \
                patch.object(quality, "process", side_effect=process):
            path = Path(folder)
            records = quality.green({"production_changed": False, "test_files": [legacy.TEST_PATH]},
                                    path / "candidate", path / "evidence", path / "before", {})
        return next(record for record in records if record["gate"] == "MAVEN-JAVA-21"), built

    def test_a_failure_in_the_other_module_runs_the_approved_source(self):
        record, built = self.green(legacy.CFG["quality"]["modules"][1])
        self.assertEqual(built, ["MAVEN-JAVA-21"], "pkg.T failed in the other module: it is not the task's own test")
        self.assertEqual(record["baseline"], {"passed": True})
        self.assertEqual(record["failure_details"][0]["module"], legacy.CFG["quality"]["modules"][1],
                         "the failure is kept with the module of its report")

    def test_a_failure_in_the_tasks_own_module_runs_nothing_more(self):
        record, built = self.green(legacy.CFG["quality"]["modules"][0])
        self.assertEqual(built, [], "pkg.T failed in the module of the task's test file")
        self.assertNotIn("baseline", record)
        self.assertEqual(record["failure_details"][0]["module"], legacy.CFG["quality"]["modules"][0])


class CorrectionRouteTest(resilience.Fixture):
    """Which failures the implementation writer may call a defect in the task's own tests."""

    approved = resilience.GreenFailureRouteTest.approved
    prompts = resilience.GreenFailureRouteTest.prompts
    moves = resilience.GreenFailureRouteTest.moves

    def setUp(self):
        super().setUp()
        self.developer_report, self.developer_changes = resilience.POINTS_AT_TEST, []

    def failed_in(self, module):
        details = [{**resilience.FAILED_TEST, "module": module}]
        return self.approved([[{**resilience.GREEN_FAILURE, "failure_details": details}]])

    def test_a_class_of_the_same_name_in_another_module_is_not_offered_as_the_tasks_own_test(self):
        flow = self.failed_in("shop-functions")
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "proposed no file changes.*--retry-agent"):
            flow.advance()
        developer, = self.prompts("correct")
        self.assertNotIn("returns to the test writer", developer)
        self.assertNotIn(("IMPLEMENTATION", "TEST_IMPLEMENTATION"), self.moves(flow))

    def test_the_same_failure_in_the_tasks_own_module_goes_back_to_the_test_writer(self):
        flow = self.failed_in("shop-dsl")
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertIn(("IMPLEMENTATION", "TEST_IMPLEMENTATION"), self.moves(flow))

    def test_approved_line_changes_are_not_looked_for_in_another_modules_class(self):
        flow = self.approved([])
        old = "class T:\n    def test_total(self):\n        self.assertEqual(1, price())\n"
        (self.root / legacy.TEST_PATH).write_text(old)
        flow.data["refinement"]["test_updates"] = [{"path": legacy.TEST_PATH, "before": "x", "after": "y", "reason": "r"}]
        flow.data["before_updates"] = {legacy.TEST_PATH: old}
        test = {"suite": "pkg.T", "test": "T.test_total"}
        self.assertTrue(flow.in_updated_tests([test]), "fixture: the test existed in the task's test file")
        self.assertTrue(flow.in_updated_tests([{**test, "module": "shop-dsl"}]))
        self.assertTrue(flow.in_updated_tests([{**test, "suite": "pkg.T$Inner", "module": "shop-dsl"}]))
        self.assertFalse(flow.in_updated_tests([{**test, "module": "shop-functions"}]),
                         "the same class name in another module is another file")


if __name__ == "__main__":
    unittest.main()
