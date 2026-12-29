"""A reviewed JVM task may update existing tests after RED in a second module."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import module_red
from verrun.core import Blocked, State, json_sha, load_config
from verrun.intake import validate_scope
from verrun.quality import Quality, red_command
from verrun.workflow import Workflow


UNIT = "{module}/target/surefire-reports/TEST-*.xml"
NEW = "payments/src/test/java/demo/LargeDiscountTest.java"
OLD = "payments/src/test/java/demo/DiscountTest.java"
OTHER = "orders/src/test/java/demo/InvoiceTest.java"
LINE = "    assertEquals(10, percent());"


class BeforeGreenModulesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        cfg = load_config(Path(__file__).parent / "fixtures/maven-project/.verrun/verrun.toml", include_local=False)
        cfg["workspace"]["prefixes"] = ["payments/src/", "orders/src/"]
        self.options = cfg["quality"]
        self.options.update(build_directories=["target"], modules=["orders", "payments"],
                            red={"reports": UNIT, "selector_kind": "jvm_class", "argv": ["build", "{module}", "{suite}"]},
                            checks=[{"name": "CHECK", "reports": {m: UNIT.format(module=m)
                                                                 for m in ("payments", "orders")}}])
        updates = []
        for path in (OLD, OTHER):
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f"package demo;\nclass {file.stem} {{\n  @Test void price() {{\n{LINE}\n  }}\n}}\n")
            updates.append(dict(path=path, before=LINE, after=LINE.replace("10", "15"),
                                reason="The discount changed", phase="before_green"))
        task = dict(id="F001", directory=".verrun/local/tasks/F001", paths=[], pipeline="standard",
                    verification="red", red_suite="demo.LargeDiscountTest", red_marker="EXPECTED_FAIL",
                    red_selector_kind="jvm_class", test_files=[OTHER, OLD, NEW],
                    implementation_files=["payments/src/main/java/demo/Discount.java"], test_updates=updates)
        self.flow = Workflow(self.root, cfg, task, State(self.root / "state", task), None, None)
        self.flow.data["refinement"] = task.copy()
        self.task = task

    def scope(self, **changes):
        validate_scope(self.root, self.flow.cfg, {**self.task, **changes})

    def test_reviewed_late_updates_do_not_participate_in_red(self):
        self.scope()
        self.assertEqual(red_command(self.task, self.options["red"], self.options),
                         (["build", "payments", "demo.LargeDiscountTest"], UNIT.format(module="payments")))
        self.flow.data["edits"][NEW] = "new test"
        self.assertEqual(self.flow.use_test_updates(before_red=True), [])
        self.flow.lock_red_tests()
        self.assertEqual(self.flow.use_test_updates(), [OTHER, OLD])
        self.assertEqual(self.flow.tests_in_red(), {NEW: "new test"})
        self.flow.require_red_tests()
        self.flow.require_approved_test_lines()
        self.assertFalse(module_red.companions(self.options, self.task))

    def test_reject_wrong_suite_unreviewed_route_or_new_test_in_other_module(self):
        for changes in (dict(red_suite="demo.Missing"), dict(red_suite="demo.InvoiceTest"),
                        dict(pipeline="fast"), dict(test_updates=self.task["test_updates"][:1]),
                        dict(test_files=[NEW, OLD, OTHER, OTHER.replace("Invoice", "Added")])):
            with self.subTest(changes=changes), self.assertRaises(Blocked):
                self.scope(**changes)
        del self.task["test_updates"][1]["phase"]
        with self.assertRaises(Blocked):
            self.scope()

    def test_reject_an_additional_method_in_the_approved_replacement(self):
        item = self.task["test_updates"][1]
        approved = item["after"]
        for extra in ("@Test void extra()", "@TestFactory Stream<DynamicTest> extra()"):
            item["after"] = approved + "\n  }\n  " + extra + " {"
            with self.subTest(extra=extra), self.assertRaises(Blocked):
                self.scope()

    def test_a_declared_layout_must_bind_the_secondary_source_and_unit_report(self):
        layout = [dict(path=m, unit_sources=["src/test"], unit_reports=[UNIT.format(module=m)],
                       integration_reports=[], integration_sources=[]) for m in self.options["modules"]]
        self.options["module_layout"] = layout
        self.scope()
        layout[0]["unit_sources"] = ["src/other"]
        with self.assertRaises(Blocked):
            self.scope()
        layout[0]["unit_sources"] = ["src/test"]
        layout[0]["unit_reports"] = []
        with self.assertRaises(Blocked):
            self.scope()

    def test_a_test_writer_or_import_cannot_add_lines_to_the_other_module(self):
        extra = '  @Test void extra() { fail("EXPECTED_FAIL"); }\n'
        content = (self.root / OTHER).read_text()[:-2] + extra + "}\n"
        with self.assertRaisesRegex(Blocked, "before_green"):
            self.flow.apply({"changes": [{"path": OTHER, "content": content}]}, tests=True)
        self.flow.use_test_updates()
        self.flow.data["edits"][OTHER] = content.replace("10", "15")
        with self.assertRaisesRegex(Blocked, "before_green"):
            self.flow.require_approved_test_lines()

    def test_each_module_needs_one_mandatory_matching_report(self):
        reports = self.options["checks"][0]["reports"]
        reports["duplicate"] = reports["orders"]
        with self.assertRaises(Blocked):
            self.scope()
        reports.clear()
        with self.assertRaises(Blocked):
            self.scope()

    def test_green_needs_both_classes_and_primary_in_their_own_groups_even_on_replay(self):
        quality = Quality(self.flow.cfg, cache=self.root / "cache")

        def build(argv, *args, **kwargs):
            self.assertEqual(argv, ["build", "payments", self.task["red_suite"]])
            report = self.root / UNIT.format(module="payments").replace("*", "example")
            report.parent.mkdir(parents=True)
            report.write_text('<testsuite name="example" tests="1" failures="1" errors="0">'
                              '<testcase classname="demo.LargeDiscountTest" name="large">'
                              '<failure type="AssertionError" message="EXPECTED_FAIL"/></testcase></testsuite>')
            return SimpleNamespace(code=1, stdout="", stderr=""), {}

        with patch.object(quality, "process", side_effect=build):
            result, = quality.red({**self.task, "red_file_new": True}, self.root, self.root / "evidence")
        self.assertTrue(result["passed"])
        primary, = result["red_tests"]
        self.assertEqual(primary["module"], "payments")
        old = {**primary, "class": "demo.DiscountTest", "name": "price"}
        other = {**old, "module": "orders", "class": "demo.InvoiceTest"}
        cases = {"CHECK-payments": [(primary, "passed"), (old, "passed")], "CHECK-orders": [(other, "passed")]}
        inventory = {}
        module_red.record_primary(self.options, self.task, [primary], cases, inventory)
        records = [{"baseline_inventory": inventory}]
        module_red.verify_primary(self.options, self.task, [primary], records)
        inventory["red_group"] = json_sha(["CHECK-payments", [primary]])
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            module_red.verify_primary(self.options, self.task, [primary], records)
        for identity in (primary, old, other):
            group = "CHECK-" + identity["module"]
            wrong = {g: list(items) for g, items in cases.items()}
            wrong[group].remove((identity, "passed"))
            wrong["CHECK-orders" if group == "CHECK-payments" else "CHECK-payments"].append((identity, "passed"))
            with self.subTest(identity=identity), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                module_red.record_primary(self.options, self.task, [primary], wrong, {})
