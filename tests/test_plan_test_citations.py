"""A plan may cite an existing test run by a named check without acquiring write access."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import plan_scope
from verrun.contract import acceptance
from verrun.core import load_config
from verrun.workflow_plan import PlanRound


PROJECT = Path(__file__).resolve().parent / "fixtures/maven-project"
SOURCE = "shop-dsl/src/test/kotlin/"
EDIT = SOURCE + "CartTest.kt"
EXISTING = SOURCE + "PriceTest.kt"
CHECK = "[check: MAVEN-JAVA-21]"
CITATION = f"[test: {EXISTING}]"
UNIT = "shop-dsl/target/surefire-reports/TEST-*.xml"
INTEGRATION = "shop-dsl/target/failsafe-reports/TEST-*.xml"


class PlanTestCitations(unittest.TestCase):
    def setUp(self):
        flow = self.flow = PlanRound()
        flow.cfg = load_config(PROJECT / ".verrun/verrun.toml", include_local=False)
        self.quality = flow.cfg["quality"]
        self.manifest = {EXISTING: {"kind": "F"}, EDIT: {"kind": "F"}}
        flow.data = {"baseline": {"manifest": self.manifest, "untracked": []}}
        flow.task = {"id": "F001", "test_files": [EDIT], "implementation_files": [], "production_changed": True}
        flow.root = PROJECT
        flow.test_updates = flow.updated_paths = lambda: []

    def check(self, plan):
        self.flow.check_plan(plan, [{"path": self.flow.task["test_files"][0], "change": "add_tests"}])

    def test_citations_before_or_after_checks_never_add_a_write_or_refinement_route(self):
        for plan in (f"AC8 Existing regressions. {CITATION} {CHECK} [check: MAVEN-JAVA-11]",
                     f"{CHECK} runs\n{CITATION} [test: {EDIT}]"):
            self.check(plan)
        self.assertEqual(plan_scope.operations(self.flow), {"add_tests": [EDIT]})
        with self.assertRaisesRegex(plan_scope.PlanConflict, "not among the files approved"):
            self.flow.check_plan(plan, [{"path": EXISTING, "change": "add_tests"}])
        self.assertIn("outside test_files", acceptance.problem(self.flow.cfg, self.flow.task, [plan]))

    def test_every_test_requires_its_own_route_in_the_same_clause(self):
        for plan in (CITATION, f"{CITATION} [test: {EDIT}]", f"{CITATION} [check: CONSUMERS]",
                     f"{CITATION} {CHECK} [check: UNKNOWN]", f"{CITATION} {CHECK} [test: Missing.kt]",
                     *(CITATION + sep + CHECK for sep in (". ", "; ", " but ", "\n- ", "\nAC2 ", "\n\n"))):
            with self.subTest(plan), self.assertRaises(plan_scope.EvidenceConflict):
                self.check(plan)

    def rejection(self, plan):
        with self.assertRaises(plan_scope.EvidenceConflict) as stop:
            self.check(plan)
        return stop.exception.reason

    def test_one_repair_lists_the_matching_checks_for_each_uncovered_read_only_test(self):
        other = SOURCE + "DiscountTest.kt"
        self.manifest[other] = {"kind": "F"}
        plan = (f"AC2 {CITATION} [test: {EDIT}] [check: CONSUMERS].\n"
                f"- AC3 [test: {other}]. {CHECK}\n- AC4 {CITATION}")
        reason = self.rejection(plan)
        self.assertIn("AC2 requires a test outside test_files", reason)
        self.assertIn("same clause", reason)
        for path in (EXISTING, other):
            self.assertEqual(reason.count(path), 1)
            self.assertIn(f"[test: {path}] with {CHECK} or [check: MAVEN-JAVA-11]", reason)
        for text in (EDIT, "CONSUMERS", "scripts/test-consumers.sh"):
            self.assertNotIn(text, reason)
        self.check(f"{CITATION} {CHECK}. [test: {other}] [check: MAVEN-JAVA-11]")
        self.assertEqual(plan_scope.operations(self.flow), {"add_tests": [EDIT]})

    def test_repair_suggests_only_applicable_checks_and_only_for_the_failing_citation(self):
        other = SOURCE + "DiscountTest.kt"
        self.manifest[other] = {"kind": "F"}
        self.quality["checks"][0]["when"] = "production"
        self.flow.task["production_changed"] = False
        reason = self.rejection(f"[test: {other}] [check: MAVEN-JAVA-11]. {CITATION} [check: UNKNOWN]")
        self.assertIn("an unavailable quality check", reason)
        self.assertIn(f"{CITATION} with [check: MAVEN-JAVA-11]", reason)
        for text in (other, "MAVEN-JAVA-21", "UNKNOWN"):
            self.assertNotIn(text, reason)

    def test_repair_omits_untrusted_paths_and_prose_and_leaves_refinement_unchanged(self):
        for name in ("Missing", "Untracked", "Untrusted [check: FAKE", "sk-0123456789abcdef", "Long" * 70):
            path = SOURCE + name + "Test.kt"
            if name != "Missing":
                self.manifest[path] = {"kind": "F"}
            if name == "Untracked":
                self.flow.data["baseline"]["untracked"] = [path]
            reason = self.rejection(f"AC8 private draft [test: {path}]")
            self.assertIn("an applicable [check: NAME]", reason)
            self.assertNotIn("private draft", reason)
            self.assertNotIn(name, reason)
        self.assertNotIn(EXISTING, acceptance.problem(self.flow.cfg, self.flow.task, [CITATION]))

    def test_mixed_failure_keeps_the_guidance_for_the_other_problem(self):
        for other in ("Run javap", "[check: UNKNOWN]", "[test: Missing.kt]"):
            with self.subTest(other=other):
                reason = self.rejection(f"{other}. {CITATION}")
                self.assertIn("ask the owner", reason)
                self.assertIn(f"{CITATION} with {CHECK}", reason)

    def test_repair_caps_distinct_paths_in_citation_order_without_accepting_other_gaps(self):
        paths = [SOURCE + f"Item{i}Test.kt" for i in reversed(range(6))]
        self.manifest.update({path: {"kind": "F"} for path in paths})
        plan = " ".join(f"[test: {path}]" for path in paths)
        reason = self.rejection(plan)
        self.assertEqual(reason.count("[test: "), 5)
        self.assertNotIn(paths[-1], reason)
        self.assertLess(reason.index(paths[0]), reason.index(paths[1]))
        self.assertIn(paths[-1], self.rejection(f"{plan.rsplit('[test:', 1)[0]}{CHECK}. [test: {paths[-1]}]"))

    def test_read_only_test_cannot_supply_unconfigured_executions(self):
        for command in ("javap", "CompatProbe", "a scratch probe"):
            with self.subTest(command), self.assertRaises(plan_scope.EvidenceConflict):
                self.check(f"Run {command} {CITATION} {CHECK}")

    def test_only_tracked_surviving_regular_files_in_the_approved_baseline(self):
        plan = f"{CITATION} {CHECK}"
        baseline = self.flow.data["baseline"]
        self.manifest[EXISTING] = {"kind": "X"}
        self.check(plan)
        for bad in ({}, {"manifest": self.manifest}, dict(baseline, untracked=[EXISTING]), dict(baseline, manifest={}),
                    *(dict(baseline, manifest={EXISTING: {"kind": kind}}) for kind in ("M", "L"))):
            with self.subTest(bad), self.assertRaises(plan_scope.EvidenceConflict):
                self.flow.data["baseline"] = bad
                self.check(plan)
        self.flow.data["baseline"] = baseline
        self.flow.task["delete_files"] = [EXISTING]
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(plan)

    def test_unsafe_unselected_derived_and_non_test_sources_are_refused_even_if_listed(self):
        self.quality["derived"] = [{"name": "generate", "paths": [SOURCE + "GeneratedTest.kt"]}]
        for path in ("README.md", "shop-dsl/src/main/kotlin/PriceTest.kt", SOURCE + "PriceTest.kt.method",
                     SOURCE + "../PriceTest.kt", SOURCE + "/PriceTest.kt", SOURCE + ".env/PriceTest.kt",
                     SOURCE + "Bad\tTest.kt", SOURCE + "target/PriceTest.kt", SOURCE + "GeneratedTest.kt",
                     SOURCE + "Helper.kt"):
            with self.subTest(path), self.assertRaises(plan_scope.EvidenceConflict):
                self.manifest[path] = {"kind": "F"}
                self.check(f"[test: {path}] {CHECK}")
        self.flow.cfg["workspace"] = {"files": [], "prefixes": []}
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(f"{CITATION} {CHECK}")

    def test_check_must_apply_and_collect_the_right_module_and_report(self):
        check = self.quality["checks"][0]
        for pattern in (None, UNIT.replace("shop-dsl", "shop-functions"), "shop-dsl/target/other.xml", INTEGRATION):
            check["reports"] = {"selected": pattern} if pattern else {}
            with self.subTest(pattern), self.assertRaises(plan_scope.EvidenceConflict):
                self.check(f"{CITATION} {CHECK}")
        path = SOURCE + "PriceIT.kt"
        self.manifest[path] = {"kind": "F"}
        self.check(f"[test: {path}] {CHECK}")
        check["reports"] = {"selected": UNIT}
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(f"[test: {path}] {CHECK}")
        check["when"] = "production"
        self.flow.task["production_changed"] = False
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(f"{CITATION} {CHECK}")

    def test_explicit_class_mapping_takes_precedence_over_module_guess(self):
        self.quality["test_classes"] = [dict(root=SOURCE.rstrip("/"), suffixes=["Test.kt"], module="shop-dsl",
                                             check="MAVEN-JAVA-11", report="shop-dsl")]
        self.check(f"{CITATION} [check: MAVEN-JAVA-11]")
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(f"{CITATION} {CHECK}")

    def test_layout_separates_integration_tests_in_a_shared_unit_source_folder(self):
        self.quality["module_layout"] = [dict(path="shop-dsl", unit_sources=["src/test"], unit_reports=[UNIT],
                                              integration_reports=[INTEGRATION]), dict(path="shop-functions")]
        self.quality["checks"][2]["reports"] = {"integration": INTEGRATION}
        path = SOURCE + "PriceIT.kt"
        self.manifest[path] = {"kind": "F"}
        self.check(f"[test: {path}] [check: MAVEN-JAVA-11]")
        for plan in (f"[test: {path}] {CHECK}", f"{CITATION} [check: MAVEN-JAVA-11]"):
            with self.subTest(plan), self.assertRaises(plan_scope.EvidenceConflict):
                self.check(plan)

    def test_layout_requires_a_matching_source_report_and_affected_module(self):
        row = dict(path="shop-dsl", unit_sources=["src/test"], unit_reports=[UNIT])
        self.quality["module_layout"] = [row, dict(path="shop-functions")]
        self.flow.task["test_files"] = ["shop-functions/src/test/kotlin/CartTest.kt"]
        plan = f"{CITATION} {CHECK}"
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(plan)
        row["depends_on"] = ["shop-functions"]
        self.check(plan)
        for helper in (SOURCE + "Helper.kt", SOURCE + "OtherTest.py", "shop-dsl/src/test/data/OtherTest.kt"):
            self.manifest[helper] = {"kind": "F"}
            with self.subTest(helper), self.assertRaises(plan_scope.EvidenceConflict):
                self.check(f"[test: {helper}] {CHECK}")
        row["unit_sources"] = ["src/other"]
        with self.assertRaises(plan_scope.EvidenceConflict):
            self.check(plan)
