"""Nested selectors and graph-directed checks with synthetic reports and no build clients."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import module_red, targeted_green
from verrun.core import Blocked
from verrun.provider_contract import ProcessResult
from verrun.quality import Quality, red_command
from verrun.test_selectors import selected_failure

UNIT = "{module}/build/test-results/test/TEST-*.xml"
EXTRA = "shop/api/build/test-results/intTest/TEST-*.xml"
PRIMARY = "shop/domain/src/test/kotlin/shop/AmountTest.kt"
COMPANION = "shop/api/src/intTest/java/shop/ReceiptIT.java"
TASK = dict(verification="red", test_files=[COMPANION, PRIMARY], red_suite="shop.AmountTest")
CHANGE = dict(verification="preserve", kind="refactor",
              implementation_files=["shop/domain/src/main/kotlin/shop/Amount.kt"])


def options():
    graph = {"audit": [], "shop/domain": [], "shop/service": ["shop/domain"], "shop/api": ["shop/service"]}
    layout = [dict(path=path, unit_sources=["src/test"], unit_reports=[UNIT.format(module=path)],
                   integration_sources=["src/intTest"] if path == "shop/api" else [],
                   integration_reports=[EXTRA] if path == "shop/api" else [], depends_on=dependencies)
              for path, dependencies in graph.items()]
    checks = [dict(name=module.split("/")[-1].upper(), argv=["run", module],
                   reports={"unit": UNIT.format(module=module)}) for module in graph]
    checks[-1]["reports"]["it"] = EXTRA
    red = dict(selector_kind="jvm_class", reports=UNIT, argv=["./gradlew", ":{module}:test", "--tests", "{suite}"])
    return dict(module_layout=layout, modules=list(graph), checks=checks, red=red,
                build_directories=["build"], java_versions=[])


class NestedSelectorTest(unittest.TestCase):
    def test_parent_report_cannot_substitute_for_child_report(self):
        failure = {"module": "shop", "class": TASK["red_suite"], "suite": "shop.AmountTest"}
        self.assertFalse(selected_failure(TASK, failure, "jvm_class"))
        self.assertTrue(selected_failure(TASK, dict(failure, module="shop/domain"), "jvm_class"))

    def test_missing_or_wrong_module_group_is_never_accepted(self):
        for pattern in ("shop/build/test-results/intTest/TEST-*.xml", UNIT.format(module="shop/api")):
            cfg = options()
            cfg["checks"][-1]["reports"]["it"] = pattern
            with self.subTest(pattern=pattern), self.assertRaisesRegex(Blocked, "report group"):
                module_red.companions(cfg, TASK)

    def test_source_from_another_set_must_not_borrow_the_declared_group(self):
        for source in ("src/it", "src/integrationTest", "src/test"):
            other = COMPANION.replace("src/intTest", source)
            with self.subTest(source=source), self.assertRaisesRegex(Blocked, "separate integration"):
                module_red.companions(options(), dict(TASK, test_files=[PRIMARY, other]))

    def test_custom_source_and_report_belong_to_the_exact_project(self):
        self.assertEqual(module_red.primary_group(options(), TASK), "DOMAIN-unit")
        self.assertEqual({item.identity for item in module_red.companions(options(), TASK)},
                         {("API-it", "shop/api", "shop.ReceiptIT")})

    def test_shared_unit_and_integration_source_only_admits_conventional_companions(self):
        cfg = options()
        cfg["module_layout"][-1]["integration_sources"] = ["src/test"]
        it = COMPANION.replace("src/intTest", "src/test")
        companion, = module_red.companions(cfg, dict(TASK, test_files=[PRIMARY, it]))
        self.assertEqual(companion.identity, ("API-it", "shop/api", "shop.ReceiptIT"))
        with self.assertRaisesRegex(Blocked, "separate integration"):
            module_red.companions(cfg, dict(TASK, test_files=[PRIMARY, it.replace("IT.java", "Test.java")]))

    def test_executions_use_declared_module_even_for_nonstandard_source_roots(self):
        cfg = options()
        cfg["module_layout"][1]["unit_sources"] = ["tests"]
        file = PRIMARY.replace("src/test", "tests")
        task = dict(TASK, test_files=[file], red_marker="wrong")
        with self.assertRaisesRegex(Blocked, "configured module"):
            red_command(dict(task, test_files=[file.replace("shop/", "other/")]), cfg["red"], cfg)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            quality = Quality({"quality": cfg})

            def run(argv, cwd, evidence, name, *args, **kwargs):
                self.assertIn(":shop:domain:test", argv)
                path = root / UNIT.format(module="shop/domain").replace("*", "Amount")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('<testsuite name="shop.AmountTest" tests="1" failures="0" errors="0" skipped="0">'
                                '<testcase name="rounds" classname="shop.AmountTest"/></testsuite>')
                return ProcessResult(argv, 0, 0, "", ""), dict(gate=name, exit_code=0)

            with patch.object(quality, "process", side_effect=run) as invoked:
                red, = quality.red(task, root, root / "red")
                self.assertEqual(red["tests"], 1)
                self.assertFalse(red["passed"])
                self.assertIsNone(targeted_green.failure(quality, task, root, root / "focused"))
                self.assertEqual(invoked.call_count, 2)

    def test_module_argument_and_report_prefix_follow_different_syntaxes(self):
        cfg = options()
        argv, report = red_command(TASK, cfg["red"])
        self.assertEqual(argv, ["./gradlew", ":shop:domain:test", "--tests", "shop.AmountTest"])
        self.assertEqual(report, UNIT.format(module="shop/domain"))
        cfg["red"]["argv"] = ["mvn", "-pl", "{module}", "-Dtest={class}"]
        self.assertEqual(red_command(TASK, cfg["red"])[0], ["mvn", "-pl", "shop/domain", "-Dtest=AmountTest"])


class ModuleSchedulingTest(unittest.TestCase):
    def run_checks(self, cfg, *, failed=None, task=CHANGE, baseline=False):
        quality = Quality({"quality": cfg})
        called = []

        def run(check, *args):
            called.append(check["name"])
            return dict(gate=check["name"], passed=check["name"] != failed, failure_details=[])

        with tempfile.TemporaryDirectory() as tmp, patch.object(quality, "check", side_effect=run):
            path = Path(tmp)
            records = quality.green(task, path, path, path, {},
                                    None if baseline else [{"gate": "DIFF-1", "passed": True}])
        return called, [record for record in records if not record["gate"].startswith("DIFF-")]

    def test_two_hops_away_failure_precedes_unrelated_build_but_cannot_be_green(self):
        called, records = self.run_checks(options(), failed="API")
        self.assertEqual(called, ["DOMAIN", "SERVICE", "API"])
        self.assertEqual({item["gate"] for item in records if not item["passed"]}, {"API", "AUDIT"})

    def test_aggregate_and_unrelated_check_commands_do_not_move(self):
        for index, replacement in ((0, {}), (2, {"unknown": "build/other/*.xml"}),
                                   (1, {"first": UNIT.format(module="audit"),
                                        "second": UNIT.format(module="shop/domain")})):
            with self.subTest(replacement=replacement):
                cfg = options()
                cfg["checks"][index]["reports"] = replacement
                self.assertEqual(self.run_checks(cfg)[0], ["AUDIT", "DOMAIN", "SERVICE", "API"])

    def test_accepted_candidate_still_needs_every_configured_check(self):
        cfg = options()
        called, records = self.run_checks(cfg)
        self.assertEqual(called, ["DOMAIN", "SERVICE", "API", "AUDIT"])
        self.assertTrue(all(record["passed"] for record in records))
        self.assertEqual(self.run_checks(cfg, baseline=True)[0], ["AUDIT", "DOMAIN", "SERVICE", "API"])
        global_change = dict(CHANGE, implementation_files=["settings.gradle", *CHANGE["implementation_files"]])
        self.assertEqual(self.run_checks(cfg, task=global_change)[0], ["AUDIT", "DOMAIN", "SERVICE", "API"])


if __name__ == "__main__":
    unittest.main()
