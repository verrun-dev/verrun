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
from verrun.intake import validate_scope
from verrun.quality import Quality, red_command
from verrun.workflow import Workflow


SOURCE = "payments/src/main/java/demo/Price.java"
UNIT = "{module}/target/surefire-reports/TEST-*.xml"
FIRST = "payments/src/test/java/demo/PriceTest.java"
SECOND = "payments/src/test/java/demo/TaxTest.java"
OWNER = "demo.PriceTest"
IT = "orders/src/test/java/demo/PriceIT.java"
INTEGRATION = "orders/target/failsafe-reports/TEST-*.xml"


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
        self.original = {"second": []}
        self.extra = {"first": [], "second": [(OWNER, "correctPrice")]}
        self.files({FIRST: source("PriceTest")})
        self.flow.state.save()

    def run_green(self, number):
        self.flow.data["edits"][SOURCE] = f"package demo; class Price {{ int value = {number}; }}\n"
        return self.flow.quality_run("green")[-1]

    def cross_module(self):
        self.flow.cfg["workspace"]["prefixes"] = ["payments/src/", "orders/src/"]
        self.options.update(integration_reports=[INTEGRATION])
        self.options["red"].update(selector_kind="jvm_class", argv=["build", "{module}", "{suite}"])
        self.options["checks"][0]["reports"]["integration"] = INTEGRATION
        self.extra["integration"] = [("demo.PriceIT", "correctPrice")]
        self.flow.task.update(verification="red", red_suite=OWNER, red_selector_kind="jvm_class",
                              pipeline="standard", paths=[])
        accepted = [{"module": "payments", "suite": "example", "class": OWNER, "name": "correctPrice"}]
        self.flow.data["red_tests"] = accepted
        self.enterContext(patch.object(Quality, "red", return_value=[{"red_tests": accepted, "passed": True}]))
        self.files({IT: source("PriceIT"), FIRST: source("PriceTest")})

    def scope(self, **changes):
        validate_scope(self.flow.root, self.flow.cfg, {**self.flow.task, **changes})

    def test_multi_module_scope_guidance_matches_the_selector_and_verification(self):
        self.cross_module()
        self.options.pop("integration_reports")
        del self.options["checks"][0]["reports"]["integration"]
        self.scope(verification="green", red_suite=None)
        self.scope(verification="preserve", red_suite=None)
        with self.assertRaisesRegex(Blocked, "one configured module"):
            self.scope()
        wording = self.flow.scope_wording()["test_scope"]
        self.assertIn("GREEN may span modules", wording)
        self.assertIn("preserve across modules", wording)
        self.assertIn("red_suite to null", wording)
        self.assertIn("RED normally needs one module", wording)
        self.assertNotIn("all under one top folder", wording)
        self.assertNotIn("integration tests in other listed modules", wording)

    def preserve_modules(self):
        self.cross_module()
        self.flow.task.update(kind="refactor", verification="preserve", red_suite=None)
        self.flow.data.pop("red_tests")
        self.scope()

    def test_preserve_across_modules_accepts_trailing_integration_and_rechecks_both_proofs(self):
        self.preserve_modules()
        before = self.flow.quality_run("green", characterisation=True)
        self.flow.data["edits"][SOURCE] = "package demo; final class Price {}\n"
        after = self.flow.quality_run("green")
        self.assertEqual(after[-1]["integration_status"], "VERIFIED")
        self.flow.require_preserved_tests(after, before)
        self.assertEqual(len(self.flow.preserved_inventory(before)), 2)
        self.assertEqual({item.identity for item in self.flow.required_test_classes()},
                         {("CHECK-integration", "orders", "demo.PriceIT"), ("CHECK-second", "payments", OWNER)})
        builds = len(self.calls)
        replay = self.flow.quality_run("green", characterisation=True)
        self.flow.require_preserved_tests(self.flow.quality_run("green"), replay)
        self.assertEqual(len(self.calls), builds)
        self.assertIn("red_suite", self.flow.scope_wording()["test_scope"])

    def test_preserve_rejects_a_missing_module_even_when_another_runs_more_tests(self):
        self.preserve_modules()
        self.extra["second"] = []
        self.extra["first"] = [(OWNER, "correctPrice"), (OWNER, "otherPrice")]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*PriceTest.java"):
            self.flow.quality_run("green", characterisation=True)
        self.assertFalse(self.flow.data.get("quality_checkpoints"))

    def test_preserve_final_checks_each_method_even_if_the_total_count_increases(self):
        self.preserve_modules()
        self.flow.data["edits"][IT] = source("PriceIT").replace("} }", "} @Test void checkError() {} }")
        self.extra["integration"].append(("demo.PriceIT", "checkError"))
        self.flow.quality_run("green", characterisation=True)
        self.extra["integration"][-1] = ("demo.PriceIT", "correctPrice[2]")
        self.extra["second"].append((OWNER, "another"))
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*PriceIT.checkError"):
            self.run_green(1)

    def test_preserve_only_needs_new_methods_in_changed_kotlin_classes_in_one_file(self):
        path = "payments/src/integrationTest/kotlin/demo/Scenarios.kt"
        self.options["checks"][0]["reports"]["integration"] = "payments/build/test-results/integrationTest/TEST-*.xml"
        old = ("package demo\nclass CardIT { @Test fun debit() {}\n}\n"
               "class WireIT { @Test fun transfer() {}\n}\n")
        existing = self.flow.root / path
        existing.parent.mkdir(parents=True)
        existing.write_text(old)
        fingerprint, manifest = read_manifest(self.flow.root, [SOURCE, path])
        self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
        self.original["integration"] = [("demo.CardIT", "debit"), ("demo.WireIT", "transfer")]
        changed = old.replace("debit() {}\n", "debit() {}\n@Test fun limit() {}\n")
        self.files({path: changed})
        self.flow.task.update(kind="refactor", verification="preserve", red_suite=None)
        self.extra["second"] = []
        self.extra["integration"] = [("demo.CardIT", "limit")]
        before = self.flow.quality_run("green", characterisation=True)
        self.assertEqual({item.owner for item in self.flow.required_test_classes()}, {"demo.CardIT"})
        self.run_green(1)
        self.assertEqual(len(self.flow.preserved_inventory(before)), 1)
        self.flow.data["edits"][path] = changed.replace("transfer() {}\n", "transfer() {}\n@Test fun limit() {}\n")
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*Scenarios.kt"):
            self.flow.quality_run("green", characterisation=True)
        self.extra["integration"].append(("demo.WireIT", "limit"))
        self.assertEqual(len(self.flow.preserved_inventory(self.flow.quality_run("green", characterisation=True))), 2)

    def test_preserve_replay_rejects_malformed_inventory_before_legacy_refresh(self):
        self.preserve_modules()
        record = self.flow.quality_run("green", characterisation=True)[0]
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        proof = self.flow.state.directory / record["evidence"] / class_evidence.PROOF
        proof.unlink()
        checkpoint["evidence"].pop(proof.relative_to(self.flow.state.directory).as_posix())
        checkpoint["records"][-1]["baseline_inventory"] = None
        with self.assertRaisesRegex(Blocked, "baseline test inventory"):
            self.flow.quality_run("green", characterisation=True)

    def test_preserve_replay_cannot_lose_the_proof_of_discovery(self):
        self.preserve_modules()
        record = self.flow.quality_run("green", characterisation=True)[0]
        proof = self.flow.state.directory / record["evidence"] / class_evidence.PROOF
        proof.unlink()
        with self.assertRaisesRegex(Blocked, "manifest is incomplete"):
            self.flow.quality_run("green", characterisation=True)

    def test_preserve_inventory_must_be_unambiguous_and_complete(self):
        self.preserve_modules()
        before = self.flow.quality_run("green", characterisation=True)
        gate = before[-1]
        for invalid in (None, {"reduced": [], "added": {"x": 0}}, {"reduced": [], "added": {"x": True}}):
            with self.subTest(invalid=invalid), self.assertRaises(Blocked):
                self.flow.preserved_inventory([{**gate, "baseline_inventory": invalid}])
        with self.assertRaises(Blocked):
            self.flow.preserved_inventory([gate, gate])

    def test_cross_module_red_selects_the_unit_file_even_when_listed_last(self):
        self.cross_module()
        self.scope()
        self.assertEqual(red_command(self.flow.task, self.options["red"]),
                         (["build", "payments", OWNER], UNIT.format(module="payments")))
        self.assertIn("integration tests in other listed modules", self.flow.scope_wording()["test_scope"])
        self.assertEqual(self.run_green(1)["integration_status"], "VERIFIED")
        self.assertEqual({item.identity for item in self.flow.required_test_classes()},
                         {("CHECK-integration", "orders", "demo.PriceIT")})
        self.assertEqual(self.run_green(1)["integration_status"], "VERIFIED")
        self.assertEqual(len(self.calls), 2)

    def test_cross_module_red_keeps_ambiguous_primary_and_duplicate_owner_closed(self):
        self.cross_module()
        with self.assertRaisesRegex(Blocked, "exactly one"):
            self.scope(test_files=[FIRST, FIRST.replace("payments/", "orders/")])
        with self.assertRaisesRegex(Blocked, "Ambiguous integration"):
            self.scope(test_files=[FIRST, IT, IT.replace("/java/", "/kotlin/").replace(".java", ".kt")])

    def test_cross_module_red_needs_review_and_a_module_specific_command(self):
        self.cross_module()
        with self.assertRaisesRegex(Blocked, "reviewed plan"):
            self.scope(pipeline="fast")
        with self.assertRaisesRegex(Blocked, "one configured module"):
            self.scope(verification="preserve")
        with self.assertRaisesRegex(Blocked, "separate integration"):
            self.scope(test_files=[FIRST, IT.replace("PriceIT", "OtherTest")])
        with self.assertRaisesRegex(Blocked, "reviewed plan"):
            self.scope(pipeline="removed")
        for selector in ("{suite}", "{module}"):
            self.options["red"]["argv"] = ["build", selector]
            with self.assertRaisesRegex(Blocked, "one configured module"):
                self.scope()

    def test_cross_module_red_cannot_pass_in_another_group_in_the_same_module(self):
        self.cross_module()
        self.options["checks"][0]["reports"]["unrelated"] = "payments/target/other/TEST-*.xml"
        self.extra["unrelated"], self.extra["second"] = self.extra["second"], []
        self.reject("CHECK-second")

    def test_cross_module_red_requires_a_unique_unconditional_report_for_each_module(self):
        self.cross_module()
        check = self.options["checks"][0]
        check["reports"].pop("integration")
        with self.assertRaisesRegex(Blocked, "report group for orders"):
            self.scope()
        check["reports"].update(it=INTEGRATION, duplicate=INTEGRATION)
        with self.assertRaisesRegex(Blocked, "report group for orders"):
            self.scope()
        check["when"] = "production"
        with self.assertRaisesRegex(Blocked, "report group for payments"):
            self.scope()
        self.options["integration_reports"] = []
        with self.assertRaisesRegex(Blocked, "one configured module"):
            self.scope()

    def test_another_group_or_module_cannot_cover_the_integration_test(self):
        self.cross_module()
        self.extra["first"] += self.extra["integration"]
        self.extra["second"] += self.extra["integration"]
        self.extra["integration"] = [("elsewhere.PriceIT", "correctPrice")]
        self.reject(IT)

    def test_missing_companion_edit_and_changed_package_stop_even_with_a_good_report(self):
        self.cross_module()
        text = self.flow.data["edits"].pop(IT)
        self.reject(IT)
        self.flow.data["edits"][IT] = text.replace("demo", "other")
        self.reject(IT)

    def test_existing_companion_still_needs_a_new_method_in_its_own_class(self):
        self.cross_module()
        path = self.flow.root / IT
        path.parent.mkdir(parents=True)
        path.write_text(source("PriceIT").replace("correctPrice", "oldMethod"))
        fingerprint, manifest = read_manifest(self.flow.root, [SOURCE, IT])
        self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
        self.flow.data["edits"][IT] = path.read_text()
        self.reject(IT)
        self.flow.data["edits"][IT] = path.read_text().replace("void old", "void correctPrice() {} @Test void old")
        self.extra["integration"] = []
        self.reject(IT)
        self.extra["integration"] = [("demo.PriceIT", "correctPrice")]
        self.assertEqual(self.run_green(2)["integration_status"], "VERIFIED")

    def test_each_integration_class_must_have_its_own_new_method(self):
        self.cross_module()
        other = IT.replace("PriceIT", "TaxIT")
        self.files({IT: source("PriceIT"), FIRST: source("PriceTest"), other: source("TaxIT")})
        self.scope()
        self.reject(other)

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
            methods = [("demo.Smoke", "check")] + self.original.get(label, [])
            if edited:
                methods += self.extra[label]
            body = "".join(f'<testcase classname="{owner}" name="{method}"/>' for owner, method in methods)
            path.write_text(f'<testsuite name="example" tests="{len(methods)}" errors="0" failures="0">{body}</testsuite>')
            if edited and label == getattr(self, "duplicate_group", None):
                path.with_name("TEST-copy.xml").write_bytes(path.read_bytes())
            groups[label], _ = quality.collect(workspace, pattern, evidence, report_key("CHECK", label))
            tests += len(methods)
        return [dict(gate="CHECK", passed=True, exit_code=0, reports=groups, tests=tests, failures=0,
                     errors=0, skipped=0)]

    def reject(self, path):
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*" + path):
            self.run_green(1)
        self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.assertNotIn("verified_candidate", self.flow.data)

    def order_methods(self, *, new=False, third=False):
        old = "package demo;\nclass PriceTest {\n    @Test void existing() { assert true; }\n}\n"
        if not new:
            path = self.flow.root / FIRST
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(old)
            fingerprint, manifest = read_manifest(self.flow.root, [SOURCE, FIRST])
            self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
            self.original["second"] = [(OWNER, "existing")]
        else:
            old = "package demo;\nclass PriceTest {\n}\n"
        names = ["acceptsValidOrder", "rejectsInvalidOrder"] + (["rejectsEmptyOrder"] if third else [])
        methods = "".join("    @Test void " + name + "() { assert true; }\n" for name in names)
        self.files({FIRST: old.replace("\n}\n", "\n" + methods + "}\n")})
        self.extra["second"] = [(OWNER, names[0])]

    def test_one_of_two_new_methods_in_an_existing_class_cannot_pass_green(self):
        self.order_methods()
        self.reject(r"demo\.PriceTest\.rejectsInvalidOrder.*payments.*CHECK-second")

    def test_two_of_three_new_methods_cannot_pass_green(self):
        self.order_methods(third=True)
        self.extra["second"].append((OWNER, "rejectsInvalidOrder"))
        self.reject("rejectsEmptyOrder")

    def test_missing_method_in_new_file_and_complete_retry(self):
        self.order_methods(new=True)
        self.reject("rejectsInvalidOrder")
        self.extra["second"].append((OWNER, "rejectsInvalidOrder"))
        self.assertEqual(self.run_green(2)["baseline_inventory"]["new_test_methods"], 2)

    def test_other_methods_invocations_and_report_groups_cannot_cover_a_missing_method(self):
        self.order_methods()
        self.options["checks"][0]["reports"]["other"] = "payments/target/other/TEST-*.xml"
        for group, owner, method in [("second", OWNER, "other"), ("first", OWNER, "rejectsInvalidOrder"),
                                     ("second", "other.PriceTest", "rejectsInvalidOrder"),
                                     ("second", OWNER + "$Child", "rejectsInvalidOrder"),
                                     ("other", OWNER, "rejectsInvalidOrder"),
                                     ("second", OWNER, "acceptsValidOrder(int)[2]"),
                                     ("second", OWNER, "acceptsValidOrder")]:
            with self.subTest(group=group, owner=owner, method=method):
                self.extra = {"second": [(OWNER, "acceptsValidOrder")], "first": [], "other": []}
                self.extra[group].append((owner, method))
                self.reject("rejectsInvalidOrder")

    def test_duplicate_report_file_does_not_prove_a_second_method(self):
        self.order_methods()
        self.duplicate_group = "second"
        self.reject("rejectsInvalidOrder")

    def test_gradle_invocation_labels_do_not_exempt_an_ordinary_kotlin_method(self):
        path = "src/test/kotlin/demo/PriceTest.kt"
        report = "build/test-results/test/TEST-*.xml"
        self.options.update(modules=[], red={"reports": report, "selector_kind": "jvm_class"},
                            checks=[{"name": "CHECK", "reports": {"second": report}}])
        self.files({path: """package demo
class PriceTest {
    @RepeatedTest(2) fun repeated() {}
    @ParameterizedTest @ValueSource(ints=[1]) fun param(n: Int) {}
    @DisplayName("friendly") @Test fun displayed() {}
    @Test fun first() = assert(true)
    @Test fun absent() = assert(true)
}
"""})
        self.extra["second"] = [(OWNER, name) for name in
                                ("repetition 1 of 2", "repetition 2 of 2", "[1] 1", "friendly", "first()")]
        self.reject("absent")
        self.extra["second"].append((OWNER, "absent()"))
        self.run_green(2)

    def test_existing_reports_alone_cannot_pass(self):
        self.order_methods()
        self.extra["second"] = []
        self.reject(FIRST)

    def test_complete_methods_replay_but_changed_candidate_requires_fresh_evidence(self):
        self.order_methods()
        self.extra["second"].append((OWNER, "rejectsInvalidOrder"))
        record = self.run_green(1)
        self.assertEqual(self.run_green(1), record)
        self.assertEqual(len(self.calls), 2)
        self.extra["second"].pop()
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*rejectsInvalidOrder"):
            self.run_green(2)

    def test_class_only_proof_cannot_supply_resume_or_final_approval(self):
        import json
        from verrun.checkpoints import evidence_manifest
        from verrun.core import json_sha

        self.order_methods()
        self.extra["second"].append((OWNER, "rejectsInvalidOrder"))
        record = self.run_green(1)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        folder = self.flow.state.directory / record["evidence"]
        proof = folder / class_evidence.PROOF
        self.assertNotIn("acceptsValidOrder", proof.read_text())
        item, = self.flow.required_test_classes()
        old = {json_sha(item): json_sha([item.module, item.owner, "acceptsValidOrder"])}
        proof.write_text(json.dumps(old))
        with self.assertRaisesRegex(Blocked, "evidence differs"):
            self.run_green(1)
        checkpoint["evidence"] = evidence_manifest(self.flow.state.directory, folder)
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*acceptsValidOrder"):
            self.run_green(1)
        self.flow.data["verified_candidate"] = record["candidate"]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*acceptsValidOrder"):
            self.flow.approve("final", lambda *args: self.fail("Asked without method evidence"))

    def test_changed_scope_and_parent_invalidate_saved_methods(self):
        self.order_methods()
        self.extra["second"].append((OWNER, "rejectsInvalidOrder"))
        self.run_green(1)
        self.extra["second"].pop()
        self.flow.data["baseline"]["commit"] = "b" * 40
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*rejectsInvalidOrder"):
            self.run_green(1)
        self.flow.data["baseline"]["commit"] = "a" * 40
        self.files({FIRST: self.flow.data["edits"][FIRST], SECOND: source("TaxTest")})
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*TaxTest"):
            self.run_green(1)

    def test_parameterized_repeated_nested_and_qualified_declarations(self):
        self.files({FIRST: """package demo;
class PriceTest {
    @org.junit.jupiter.api.Test @DisplayName("friendly") void display() {}
    @ParameterizedTest @ValueSource(ints={1,2}) void param(int n) {}
    @RepeatedTest(2) void repeat() {}
    @Nested class Child { @Test void nested() {} }
    // @Test void comment() {}
    String example = "@Test void fake() {}";
}
abstract class Fixture { @Test void inherited() {} }
"""})
        self.extra["second"] = [(OWNER, name) for name in
                                ("display", "param(int)[1]", "param(int)[2]", "repeat()[1]", "repeat()[2]")]
        self.reject("nested")
        self.extra["second"].append((OWNER + "$Child", "nested"))
        self.assertEqual(self.run_green(2)["baseline_inventory"]["new_test_methods"], 4)

    def test_preserve_matches_kotlin_internal_module_names_before_after_and_on_replay(self):
        path = "orders-api/src/test/kotlin/demo/PriceTest.kt"
        self.options["modules"][0] = "orders-api"
        self.options["checks"][0]["reports"]["first"] = UNIT.format(module="orders-api")
        self.files({path: """package demo
class PriceTest {
    @Test internal fun `json on GET rejects before serialization`() {}
    @Test internal fun `download prefix`(@TempDir tempDir: Path) {}
    @Nested inner class Child { @Test internal fun validOrder() {} }
    @Test fun `price$usd`() {}
    @Test internal fun fromSource() {}
}
"""})
        self.flow.task.update(kind="refactor", verification="preserve", red_suite=None)
        self.extra = {"first": [(OWNER, "json on GET rejects before serialization$orders_api"),
                                (OWNER, "download prefix$orders_api(Path)"),
                                (OWNER + "$Child", "validOrder$orders_api()"),
                                (OWNER, "price$usd"), (OWNER, "fromSource")],
                      "second": []}
        before = self.flow.quality_run("green", characterisation=True)
        self.run_green(1)
        calls = len(self.calls)
        self.assertEqual(self.flow.quality_run("green", characterisation=True), before)
        self.flow.require_preserved_tests(self.flow.quality_run("green"), before)
        self.assertEqual(len(self.calls), calls)

    def test_kotlin_module_suffix_cannot_cover_another_declaration(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        for declaration, owner, reported in [
            ("internal fun order", OWNER, "order$orders"),
            ("internal fun order", OWNER, "order$payments_extra"),
            ("internal fun order", OWNER + "$Child", "order$payments"),
            ("public fun order", OWNER, "order$payments"),
            ("/* internal */ fun order", OWNER, "order$payments"),
            ("fun `order$payments`", OWNER, "order"),
            ("internal fun `order$usd`", OWNER, "order$payments"),
        ]:
            with self.subTest(declaration=declaration, owner=owner, reported=reported):
                self.files({path: f"""package demo
internal class PriceTest {{
    @Test fun visible() {{}}
    @Test {declaration}() {{}}
}}
"""})
                self.extra["second"] = [(OWNER, "visible"), (owner, reported)]
                self.reject("PriceTest.order")

    def test_kotlin_internal_backtick_method_needs_the_exact_reported_parameter_type(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test internal fun `download prefix`(@TempDir tempDir: Path) {}
    @Test internal fun `download file`() {}
}
"""})
        for prefix, file in [("prefix$payments(File)", "file$payments"),
                             ("prefix$payments(Path)", "file$payments(Path)")]:
            with self.subTest(prefix=prefix, file=file):
                self.extra["second"] = [(OWNER, "download " + name) for name in (prefix, file)]
                self.reject("backtick method")

    def test_internal_kotlin_identifier_cannot_borrow_another_signature(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test internal fun download(@TempDir tempDir: Path) {}
    @Test internal fun other() {}
}
"""})
        self.extra["second"] = [(OWNER, "download$payments(File)"), (OWNER, "other$payments")]
        self.reject("PriceTest.download")
        self.extra["second"] = [(OWNER, "download$payments(Path)"), (OWNER, "other$payments")]
        self.run_green(1)

    def test_internal_kotlin_unknown_parameters_cannot_match_a_no_argument_alias(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test internal fun download(one: Path, two: Path) {}
    @Test internal fun other() {}
}
"""})
        self.extra["second"] = [(OWNER, "download$payments()"), (OWNER, "other$payments")]
        self.reject("PriceTest.download")

    def test_kotlin_method_missing_even_with_a_passing_backtick_test(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test fun `valid order`() {}
    @Tag("slow") @Test fun missing() {}
}
"""})
        self.extra["second"] = [(OWNER, "valid order()")]
        self.reject("missing")
        self.extra["second"].append((OWNER, "missing()"))
        self.run_green(2)

    def test_filtered_kotlin_method_must_have_its_own_report_even_with_punctuation(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        for name in ("not-run", "sone - 1", "sone + 1", "he said 'yes' {twice}"):
            with self.subTest(name=name):
                self.files({path: """package demo
class PriceTest {
    @Test fun visible() {}
    @Tag("slow") @Test fun `%s`() {}
}
""" % name})
                self.extra["second"] = [(OWNER, "visible"), (OWNER, "other + 1")]
                self.reject("backtick method")
        self.extra["second"].append((OWNER, name + "()"))
        record = self.run_green(2)
        self.assertEqual(self.run_green(2), record)

    def test_unicode_java_method_requires_exact_identity_in_existing_file_even_on_replay(self):
        from verrun.checkpoints import evidence_manifest
        import json

        self.order_methods()
        self.flow.data["edits"][FIRST] = self.flow.data["edits"][FIRST].replace("rejectsInvalidOrder", "øvreGrense")
        self.extra["second"].append((OWNER, "ovreGrense"))
        self.reject("øvreGrense")
        self.extra["second"].append((OWNER, "øvreGrense"))
        record = self.run_green(2)
        self.assertEqual(self.run_green(2), record)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        folder = self.flow.state.directory / record["evidence"]
        proof = folder / class_evidence.PROOF
        data = json.loads(proof.read_text())
        data["methods-v1"].remove(class_evidence.method_key("CHECK-second", "payments", OWNER, "øvreGrense"))
        proof.write_text(json.dumps(data))
        checkpoint["evidence"] = evidence_manifest(self.flow.state.directory, folder)
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*øvreGrense"):
            self.run_green(2)

    def test_kotlin_reported_names_with_punctuation_are_not_conflated(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test fun `sone - 1`() {}
    @Test fun `sone + 1`() {}
    @Test fun `sone + 2`() {}
}
"""})
        self.extra["second"] = [(OWNER, "sone - 1"), (OWNER, "sone + 2")]
        self.reject("backtick method")
        self.extra["second"].append((OWNER, "sone + 1"))
        self.assertEqual(self.run_green(2)["baseline_inventory"]["new_test_methods"], 3)

    def test_literal_kotlin_parameter_suffix_requires_exact_evidence_even_on_reuse(self):
        from verrun.checkpoints import evidence_manifest
        import json

        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test fun visible() {}
    @Test fun `øvreGrense(år)`() {}
}
"""})
        for wrong in ("øvreGrense", "øvreGrense()", "øvreGrense(int)[1]", "øvreGrense(måned)"):
            with self.subTest(wrong=wrong):
                self.extra["second"] = [(OWNER, "visible"), (OWNER, wrong)]
                self.reject("backtick method")
        self.extra["second"] = [(OWNER, "visible"), (OWNER, "øvreGrense(år)")]
        record = self.run_green(2)
        self.assertEqual(self.run_green(2), record)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        folder = self.flow.state.directory / record["evidence"]
        proof = folder / class_evidence.PROOF
        data = json.loads(proof.read_text())
        self.assertNotIn("øvreGrense", json.dumps(data, ensure_ascii=False))
        del data["spellings-v1"]
        proof.write_text(json.dumps(data))
        checkpoint["evidence"] = evidence_manifest(self.flow.state.directory, folder)
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*backtick method"):
            self.run_green(2)

    def test_kotlin_literal_and_parameterized_method_cannot_share_a_logical_proof(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @ParameterizedTest fun value(n: Int) {}
    @Test fun `value(int)`() {}
}
"""})
        self.extra["second"] = [(OWNER, "value(int)")]
        self.reject("backtick method")

    def test_literal_kotlin_parentheses_and_a_runner_suffix_cannot_reuse_one_method_proof(self):
        path = FIRST.replace("/java/", "/kotlin/").replace(".java", ".kt")
        self.files({path: """package demo
class PriceTest {
    @Test fun `sone + 1`() {}
    @Test fun `sone + 1()`() {}
}
"""})
        self.extra["second"] = [(OWNER, "sone + 1()")]
        self.reject("backtick method")
        self.extra["second"].append((OWNER, "sone + 1()()"))
        self.assertEqual(self.run_green(2)["baseline_inventory"]["new_test_methods"], 2)

    def test_approved_jvm_update_only_requires_no_new_method(self):
        self.order_methods()
        del self.flow.data["edits"][FIRST]
        self.flow.data["refinement"] = {"test_updates": [
            dict(path=FIRST, before="    @Test void existing() { assert true; }",
                 after="    @Test void existing() { assert 1 == 1; }", reason="Updated assertion")]}
        self.flow.use_test_updates()
        self.extra["second"] = []
        self.assertNotIn("new_test_methods", self.run_green(1)["baseline_inventory"])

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
        nested = "package demo; class TaxTest { @Nested class Nested { @ParameterizedTest void tax(int n) {} } }"
        self.files({FIRST: source("PriceTest"), SECOND: nested,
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

    def test_new_methods_in_an_existing_class_need_the_matching_report(self):
        path = self.flow.root / FIRST
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source("PriceTest").replace("correctPrice", "oldPrice"))
        fingerprint, manifest = read_manifest(self.flow.root, [SOURCE, FIRST])
        self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
        self.flow.task["kind"] = "improvement"
        old = path.read_text()
        self.flow.data["edits"][FIRST] = old + "// @Test has no effect in a comment\n"
        self.assertFalse(self.flow.required_test_classes())
        self.flow.data["edits"][FIRST] = old.replace("void old", "void correctPrice() {} @Test void old")
        self.extra["first"], self.extra["second"] = self.extra["second"], []
        self.reject(FIRST)
        self.options["test_classes"] = [dict(root="payments/src/test/java", module="payments",
                                             suffixes=["Test.java"], check="CHECK", report="second")]
        self.reject(FIRST)
        self.extra["second"] = [(OWNER + "$Nested", "correctPrice[1]")]
        self.reject("PriceTest.correctPrice")
        self.flow.data["edits"][FIRST] = old.replace(
            "@Test void old", "@Nested class Nested { @ParameterizedTest void correctPrice(int n) {} } @Test void old")
        self.run_green(2)

    def test_green_requires_the_right_class_across_task_kinds(self):
        self.extra["second"] = [("demo.OtherTest", "different")]
        for kind in ("bug", "improvement", "refactor", "security"):
            with self.subTest(kind=kind):
                self.flow.task.update(kind=kind)
                self.reject(FIRST)

    def test_preexisting_files_and_other_routes_keep_their_contract(self):
        self.flow.task.update(kind="refactor", verification="preserve")
        self.assertEqual({item.path for item in self.flow.required_test_classes()}, {FIRST})
        for kind, verification in [("feature", "red"), ("bug", "red")]:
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

    def test_spec_and_helper_files_require_only_real_unit_test_classes(self):
        spec = "payments/src/test/kotlin/demo/SecuritySpec.kt"
        helper = "payments/src/test/kotlin/demo/PriceTestHelper.kt"
        self.files({
            FIRST: source("PriceTest"),
            spec: "package demo\nclass SecuritySpec { @Test fun checksRole() {} }\n",
            helper: "package demo\nobject PriceTestHelper { fun make() = 1 }\n",
        })
        self.assertEqual({item.path for item in self.flow.required_test_classes()}, {FIRST, spec})
        # Only PriceTest reported must fail because SecuritySpec did not run.
        self.reject(spec)
        self.extra["second"] = [(OWNER, "correctPrice"), ("demo.SecuritySpec", "checksRole")]
        self.run_green(2)

    def test_nonstandard_file_needs_its_own_class_in_one_report_of_the_right_module(self):
        path = "payments/src/test/kotlin/demo/ReturnPostgresCheck.kt"
        helper = "payments/src/test/kotlin/demo/ReturnTestSupport.kt"
        self.options["checks"][0]["reports"]["integration"] = "payments/target/failsafe-reports/TEST-*.xml"
        self.files({FIRST: source("PriceTest"), helper: "class ReturnTestSupport { /* @Test */ }",
                    path: "package demo\nclass ReturnPostgresCheck { @Test fun singleRefund() {} }"})
        reported = ("demo.ReturnPostgresCheck", "singleRefund")
        self.extra["first"] = [reported]
        self.extra["integration"] = [("demo.OrderPostgresIT", "saved")]
        self.reject("ReturnPostgresCheck.kt")
        self.extra["integration"].append((reported[0], "other"))
        self.reject("singleRefund")
        self.extra["integration"].append(reported)
        passed = self.run_green(2)
        self.assertEqual(self.run_green(2), passed)
        self.assertNotIn(helper, {c.path for c in self.flow.required_test_classes()})

    def test_secondary_red_file_without_a_conventional_name_still_needs_a_report(self):
        path = FIRST.replace("PriceTest", "RefundChecks")
        self.files({FIRST: source("PriceTest"), path: source("RefundChecks")})
        self.flow.task.update(verification="red", red_suite=OWNER)
        self.reject("RefundChecks.java")

    def test_matching_integration_source_set_does_not_require_a_second_test_task(self):
        path = "payments/src/integrationTest/java/demo/RefundIT.java"
        reports = self.options["checks"][0]["reports"]
        reports["custom"] = "payments/build/test-results/intTest/TEST-*.xml"
        reports["integration"] = "payments/build/test-results/integrationTest/TEST-*.xml"
        self.options["integration_reports"] = [reports["custom"], reports["integration"]]
        self.extra["custom"] = []
        self.extra["integration"] = [("demo.RefundIT", "correctPrice")]
        self.files({FIRST: source("PriceTest"), path: source("RefundIT")})
        self.run_green(1)

    def test_nonstandard_java_file_may_be_executed_as_a_unit_test(self):
        path = FIRST.replace("PriceTest", "RefundChecks")
        self.files({FIRST: source("PriceTest"), path: source("RefundChecks")})
        self.reject("RefundChecks.java")
        self.extra["second"].append(("demo.RefundChecks", "correctPrice"))
        self.run_green(2)

    def test_each_top_level_test_even_in_a_file_with_an_explicit_rule_requires_proof(self):
        path = "payments/src/test/kotlin/demo/PriceTest.kt"
        self.options["test_classes"] = [dict(root="payments/src/test/kotlin", module="payments",
                                             suffixes=["Test.kt"], check="CHECK", report="second")]
        self.files({path: "package demo\nclass PriceTest { @Test fun correctPrice() {} }\n"
                          "class TaxCheck { @Test fun tax() {} }"})
        self.reject("PriceTest.kt")
        self.extra["second"].append(("demo.TaxCheck", "tax"))
        self.run_green(2)

    def test_invocation_or_display_labels_do_not_hide_an_unreported_sibling_class(self):
        path = "payments/src/test/kotlin/demo/RateTest.kt"
        for method in ("@ParameterizedTest @ValueSource(ints=[1]) fun missed(i:Int) {}",
                       '@Test @DisplayName("refund") fun missed() {}', "@RepeatedTest(2) fun missed() {}"):
            with self.subTest(method=method):
                self.files({path: "package demo\nclass RateTest { @Test fun ok() {} }\n"
                                  "class ReturnPostgresCheck { " + method + " }"})
                self.extra["second"] = [("demo.RateTest", "ok")]
                self.reject("RateTest.kt")
        self.extra["second"].append(("demo.ReturnPostgresCheck", "missed"))
        self.run_green(2)

    def test_custom_labels_need_class_proof_without_assuming_the_reported_method_name(self):
        path = "payments/src/test/kotlin/demo/RateTest.kt"
        self.options["checks"][0]["reports"]["second"] = "payments/build/test-results/test/TEST-*.xml"
        self.options["red"]["reports"] = "{module}/build/test-results/test/TEST-*.xml"
        self.files({path: 'package demo\nclass RateTest { @Test fun ok() {} }\n'
                          'class RefundCheck { @Test @DisplayName("refund") fun missed() {} }\n'
                          'class Helper { /* @Test */ }'})
        self.extra["second"] = [("demo.RateTest", "ok()")]
        self.reject("RateTest.kt")
        self.extra["second"].append(("demo.RefundCheck", "refund"))
        self.run_green(2)

    def test_custom_gradle_source_set_needs_its_own_module_and_matching_task_report(self):
        path = "orders/src/intTest/java/demo/ReservationFlowIT.java"
        reports = self.options["checks"][0]["reports"]
        reports["other"] = "payments/build/test-results/intTest/TEST-*.xml"
        self.files({FIRST: source("PriceTest"), path: source("ReservationFlowIT")})
        method = ("demo.ReservationFlowIT", "correctPrice")
        self.extra["other"] = [method]
        self.reject("ReservationFlowIT.java")
        reports["orders-int"] = "orders/build/test-results/intTest/TEST-*.xml"
        self.extra["orders-int"] = []
        self.extra["first"] = [method]
        self.reject("ReservationFlowIT.java")
        self.extra["orders-int"] = [method]
        self.run_green(2)

    def test_integration_test_suffix_in_src_test_still_uses_the_surefire_report(self):
        path = "payments/src/test/java/demo/CustomerIntegrationTest.java"
        self.files({path: source("CustomerIntegrationTest")})
        self.reject(path)
        self.extra["second"] = [("demo.CustomerIntegrationTest", "correctPrice")]
        result = self.run_green(2)
        self.assertEqual(result["baseline_inventory"]["required_classes"], 1)
        self.assertEqual(self.run_green(2), result)

    def test_integration_test_without_matching_report_group_fails_configuration(self):
        it_file = "payments/src/test/java/demo/ITSecurity.java"
        self.files({FIRST: source("PriceTest"), it_file: source("ITSecurity")})
        with self.assertRaisesRegex(Blocked, r"CONFIGURATION_REQUIRED.*ITSecurity\.java"):
            self.run_green(1)

    def test_kotlin_integration_file_requires_both_declared_classes_in_the_correct_group(self):
        path = "payments/src/integrationTest/kotlin/demo/Scenarios.kt"
        self.options["checks"][0]["reports"]["integration"] = "payments/build/test-results/integrationTest/TEST-*.xml"
        self.flow.task["red_selector_kind"] = "jvm_class"
        self.files({path: """package demo
class Fixture {}
class CardIT { @Test fun debit() {} }
class WireIT { @Test fun transfer() {} }
"""})
        self.extra["integration"] = [("demo.CardIT", "debit")]
        self.extra["second"] = [("demo.WireIT", "transfer")]
        self.reject("Scenarios.kt")
        self.extra["second"] = []
        self.extra["integration"].append(("demo.WireIT", "other"))
        self.reject("WireIT.transfer")
        self.extra["integration"][-1] = ("demo.WireIT", "transfer")
        result = self.run_green(2)
        self.assertEqual(result["integration_status"], "VERIFIED")
        inventory, = [gate["baseline_inventory"] for gate in self.flow.data["gates"] if "baseline_inventory" in gate]
        self.assertEqual(inventory["required_classes"], 2)
        self.assertEqual(inventory["new_test_methods"], 2)
        self.assertEqual(self.run_green(2), result)

    def test_kotlin_integration_file_with_unresolved_owners_stays_blocked(self):
        path = "payments/src/integrationTest/kotlin/demo/Scenarios.kt"
        self.files({path: "package demo\nclass CardIT { @Test fun debit() {} }\n"
                          "class OtherIT { @Test @JvmName(\"changed\") fun named() {} }"})
        self.reject("Scenarios.kt")

    def test_integration_test_in_wrong_group_or_module_fails_green(self):
        it_file = "payments/src/test/java/demo/ITSecurity.java"
        self.options["checks"][0]["reports"]["integration"] = "payments/target/failsafe-reports/TEST-*.xml"
        self.files({FIRST: source("PriceTest"), it_file: source("ITSecurity")})
        # Report written in surefire instead of failsafe cannot satisfy ITSecurity.
        self.extra["second"] = [(OWNER, "correctPrice"), ("demo.ITSecurity", "correctPrice")]
        self.extra["integration"] = []
        self.reject(it_file)
        # Running in the right failsafe group passes.
        self.extra["integration"] = [("demo.ITSecurity", "correctPrice")]
        self.run_green(2)

    def test_same_class_name_in_two_modules_requires_both_modules(self):
        orders_test = "orders/src/test/java/demo/PriceTest.java"
        self.files({FIRST: source("PriceTest"), orders_test: source("PriceTest")})
        self.extra["first"] = []
        self.extra["second"] = [(OWNER, "correctPrice")]
        self.reject(orders_test)
        self.extra["first"] = [(OWNER, "correctPrice")]
        self.run_green(2)


if __name__ == "__main__":
    unittest.main()
