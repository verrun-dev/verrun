"""A GREEN feature needs evidence for its new unit tests even in an older project configuration."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import class_evidence
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.evidence.groups import report_key
from verrun.quality import Quality
from verrun.workflow import Workflow


SOURCE = "payments/src/main/java/demo/Price.java"
UNIT = "{module}/target/surefire-reports/TEST-*.xml"
FIRST = "payments/src/test/java/demo/PriceTest.java"
SECOND = "payments/src/test/java/demo/TaxTest.java"
OWNER = "demo.PriceTest"


def source(name):
    return f"package demo;\nclass {name} {{ @Test void correctPrice() {{}} }}\n"


class FeatureEvidenceTest(unittest.TestCase):
    """Use the real report collector, inventories, checkpoints and workflow. No external build."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / SOURCE).parent.mkdir(parents=True)
        (root / SOURCE).write_text("package demo; class Price {}\n")
        cfg = load_config(Path(__file__).parent / "fixtures/maven-project/.verrun/verrun.toml", include_local=False)
        local = root / cfg["verrun"]["local_directory"]
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "verification": "green",
                "implementation_files": [SOURCE], "test_files": [], "production_changed": True}
        self.options = cfg["quality"]
        self.options.update(build_directories=["build", "target"], modules=["orders", "payments"],
                            red={"reports": UNIT}, checks=[{"name": "CHECK", "reports": {
                                "first": UNIT.format(module="orders"), "second": UNIT.format(module="payments")}}])
        quality = Quality(cfg, cache=local / "cache/consumers")
        self.flow = Workflow(root, cfg, task, State(local / task["id"], task), None, quality)
        fingerprint, manifest = read_manifest(root, [SOURCE])
        baseline = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.flow.data.update(baseline=baseline)
        self.enterContext(patch("verrun.workflow.identity", return_value=baseline))
        self.enterContext(patch.object(Quality, "runtime_identity", return_value=[{"mvn": ["fake", 1]}, {}]))
        self.enterContext(patch.object(Quality, "process", side_effect=AssertionError("unexpected build")))
        self.enterContext(patch.object(Quality, "green", autospec=True, side_effect=self.green))
        self.calls = []
        self.extra = {"first": [], "second": [(OWNER, "correctPrice")]}
        self.files({FIRST: source("PriceTest")})
        self.flow.state.save()

    def run_green(self, number):
        self.flow.data["edits"][SOURCE] = f"package demo; class Price {{ int value = {number}; }}\n"
        return self.flow.quality_run("green")[-1]

    def files(self, files):
        self.flow.task.update(kind="feature", test_files=list(files))
        self.flow.data["edits"] = dict(files)
        self.flow.data["policy_hash"] = self.flow.policy_hash()

    def green(self, quality, task, workspace, evidence, before, edited, derived=None):
        self.calls.append(workspace)
        groups, tests = {}, 0
        for label, pattern in self.options["checks"][0]["reports"].items():
            path = workspace / pattern.replace("*", "example")
            path.parent.mkdir(parents=True, exist_ok=True)
            methods = [("demo.Smoke", "check")] + (self.extra[label] if edited else [])
            body = "".join(f'<testcase classname="{owner}" name="{method}"/>' for owner, method in methods)
            path.write_text(f'<testsuite name="example" tests="{len(methods)}" errors="0" failures="0">{body}</testsuite>')
            groups[label], _ = quality.collect(workspace, pattern, evidence, report_key("CHECK", label))
            tests += len(methods)
        return [dict(gate="CHECK", passed=True, exit_code=0, reports=groups, tests=tests, failures=0,
                     errors=0, skipped=0)]

    def reject(self, path):
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*" + path):
            self.run_green(1)
        self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.assertNotIn("verified_candidate", self.flow.data)

    def test_same_class_and_method_in_a_different_module_are_not_evidence(self):
        self.extra = {"first": [(OWNER, "correctPrice")], "second": []}
        self.reject(FIRST)

    def test_unrelated_new_method_in_the_right_module_does_not_hide_the_swap(self):
        self.extra = {"first": [(OWNER, "correctPrice")], "second": [("demo.OtherTest", "added")]}
        self.reject(FIRST)

    def test_a_new_method_in_the_first_class_cannot_cover_a_missing_second_class(self):
        self.files({FIRST: source("PriceTest"), SECOND: source("TaxTest")})
        self.reject(SECOND)

    def test_same_short_name_in_a_different_package_cannot_cover_the_new_class(self):
        self.extra["second"] = [("other.PriceTest", "correctPrice")]
        self.reject(FIRST)

    def test_a_method_in_a_different_report_of_the_right_module_is_not_enough(self):
        self.options["checks"][0]["reports"]["other"] = "payments/target/other/TEST-*.xml"
        self.extra.update(second=[], other=[(OWNER, "correctPrice")])
        self.reject(FIRST)

    def test_both_new_classes_and_a_helper_pass_with_nested_and_parameterized_methods(self):
        self.files({FIRST: source("PriceTest"), SECOND: source("TaxTest"),
                    "payments/src/test/java/demo/Fixtures.java": "package demo;\nclass Fixtures {}\n"})
        self.extra["second"].append(("demo.TaxTest$Nested", "tax[4]"))
        result = self.run_green(1)
        self.assertEqual(result["baseline_inventory"]["new_test_methods"], 2)
        self.assertEqual(self.run_green(1), result)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual({item.identity for item in self.flow.required_test_classes()},
                         {("CHECK-second", "payments", OWNER), ("CHECK-second", "payments", "demo.TaxTest")})

    def test_the_same_class_in_two_modules_needs_both_reports(self):
        other = FIRST.replace("payments/", "orders/")
        self.files({FIRST: source("PriceTest"), other: source("PriceTest")})
        self.reject(other)
        self.extra["first"].append((OWNER, "correctPrice"))
        self.run_green(2)

    def test_checkpoint_must_include_per_class_proof_even_if_the_inventory_counter_survived(self):
        record = self.run_green(1)
        proof = self.flow.state.directory / record["evidence"] / class_evidence.PROOF
        self.assertTrue(proof.is_file())
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        proof.unlink()
        with self.assertRaisesRegex(Blocked, "manifest is incomplete"):
            self.run_green(1)
        checkpoint["evidence"].pop(proof.relative_to(self.flow.state.directory).as_posix())
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            self.run_green(1)
        self.assertEqual(len(self.calls), 2)

    def test_an_explicit_class_rule_controls_the_report(self):
        self.options["test_classes"] = [dict(root="payments/src/test/java", module="payments",
                                             suffixes=["Test.java"], check="CHECK", report="custom")]
        self.options["checks"][0]["reports"]["custom"] = "payments/target/custom/TEST-*.xml"
        self.extra["custom"] = []
        self.reject(FIRST)
        self.extra["custom"], self.extra["second"] = self.extra["second"], []
        self.run_green(2)

    def test_single_module_and_alternate_build_folder_use_the_configured_label(self):
        path = "src/test/kotlin/demo/RateTests.kt"
        pattern = "build/test-results/test/TEST-*.xml"
        self.options.update(modules=[], red={"reports": pattern, "selector_kind": "jvm_class"},
                            checks=[{"name": "CHECK", "reports": {"single": pattern}}])
        self.extra = {"single": [("demo.RateTests", "rate")]}
        self.files({path: "package demo\nclass RateTests { @Test fun rate() {} }\n"})
        self.run_green(1)
        item, = self.flow.required_test_classes()
        self.assertEqual(item.identity, ("CHECK-single", "", "demo.RateTests"))

    def test_preexisting_files_and_non_feature_routes_keep_their_contract(self):
        for kind, verification in [("feature", "red"), ("bug", "green"), ("refactor", "preserve")]:
            self.flow.task.update(kind=kind, verification=verification)
            self.assertFalse(self.flow.required_test_classes())
        self.flow.task.update(kind="feature", verification="green")
        self.flow.data["baseline"]["manifest"][FIRST] = {"kind": "F"}
        self.assertFalse(self.flow.required_test_classes())

    def legacy_checkpoint(self):
        record = self.run_green(1)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        checkpoint["records"][-1]["baseline_inventory"].pop("required_classes")
        proof = self.flow.state.directory / record["evidence"] / class_evidence.PROOF
        proof.unlink()
        checkpoint["evidence"].pop(proof.relative_to(self.flow.state.directory).as_posix())
        return record

    def test_final_approval_rechecks_a_legacy_checkpoint_without_class_proof(self):
        record = self.legacy_checkpoint()
        self.flow.data["verified_candidate"] = record["candidate"]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*PriceTest.java"):
            self.flow.approve("final", lambda *args: self.fail("Owner asked without class proof"))
        self.assertNotIn("final", self.flow.data["approvals"])

    def test_an_intact_count_only_checkpoint_is_rebuilt_before_reuse(self):
        old = self.legacy_checkpoint()
        new = self.run_green(1)
        self.assertNotEqual(new["evidence"], old["evidence"])
        self.assertEqual(new["baseline_inventory"]["required_classes"], 1)
        self.assertEqual(self.run_green(1), new)
        self.assertEqual(len(self.calls), 3)

    def test_a_fresh_run_after_an_old_checkpoint_still_needs_the_class(self):
        self.legacy_checkpoint()
        self.extra = {"first": [(OWNER, "correctPrice")], "second": []}
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*PriceTest.java"):
            self.run_green(1)
        self.assertEqual(len(self.calls), 3)

    def test_a_partial_rule_cannot_hide_a_second_uncovered_class(self):
        self.options["test_classes"] = [dict(root="payments/src/test/java", module="payments",
                                             suffixes=["PriceTest.java"], check="CHECK", report="second")]
        self.files({FIRST: source("PriceTest"), SECOND: source("TaxTest")})
        self.reject(SECOND)

    def test_a_missing_module_report_cannot_fall_back_to_the_global_count(self):
        self.options["checks"][0]["reports"].pop("second")
        self.extra["first"] = [(OWNER, "correctPrice")]
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*PriceTest.java"):
            self.run_green(1)
        self.assertFalse(self.flow.data.get("quality_checkpoints"))

    def test_package_comes_from_the_checked_source(self):
        self.files({FIRST: source("PriceTest").replace("package demo", "package actual")})
        self.reject(FIRST)
        self.extra["second"] = [("actual.PriceTest", "correctPrice")]
        self.run_green(2)

    def test_two_files_cannot_use_one_class_in_the_same_module(self):
        other = FIRST.replace("/demo/", "/different/")
        self.files({FIRST: source("PriceTest"), other: source("PriceTest")})
        with self.assertRaisesRegex(Blocked, "Ambiguous test class"):
            self.flow.required_test_classes()

    def test_a_different_class_in_the_new_file_cannot_use_proof_for_its_filename(self):
        self.files({FIRST: source("OtherTest")})
        self.reject(FIRST)

    def test_helpers_abstract_tests_and_integration_names_are_not_unit_classes(self):
        for name, text in [("BaseTest", "abstract class BaseTest { @Test void check() {} }"),
                           ("SetupTest", 'class SetupTest { String s = "@Test"; /* @Test */ } // @Test'),
                           ("ITShopTest", source("ITShopTest")), ("ShopIT", source("ShopIT"))]:
            with self.subTest(name=name):
                self.files({FIRST: source("PriceTest"), FIRST.replace("PriceTest", name): text})
                self.assertEqual([item.path for item in self.flow.required_test_classes()], [FIRST])

    def test_helper_before_the_test_class_does_not_change_its_identity(self):
        for helper in ("class Fixture {}", "abstract class Fixture {}"):
            with self.subTest(helper=helper):
                text = source("PriceTest").replace("class PriceTest", helper + "\nclass PriceTest")
                self.files({FIRST: text})
                self.assertEqual([item.owner for item in self.flow.required_test_classes()], [OWNER])

    def test_only_an_explicitly_missing_optional_runtime_is_exempt(self):
        check, = self.options["checks"]
        self.options["checks"].append(dict(check, name="OTHER", java=21))
        self.options["require_all_java_versions"] = False
        records = [{"gate": "OTHER", "passed": True, "missing": True}]
        self.assertEqual({item.group for item in self.flow.required_test_classes()}, {"CHECK-second", "OTHER-second"})
        self.assertEqual({item.group for item in self.flow.required_test_classes(records=records)}, {"CHECK-second"})
        self.options["checks"].remove(check)
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*PriceTest.java"):
            self.flow.required_test_classes(records=records)

    def test_file_selection_and_nonstandard_report_templates_keep_the_general_check(self):
        for rule in [dict(selector_kind="file_path"), dict(selector_kind="python_module"),
                     dict(reports="{module}/target/TEST-{suite}.xml"), dict(report_format="custom"),
                     dict(report_identity="binary_name"), dict(report_identity="classname_path")]:
            with self.subTest(rule=rule):
                self.options["red"] = {"reports": UNIT, **rule}
                self.assertFalse(self.flow.required_test_classes())


if __name__ == "__main__":
    unittest.main()
