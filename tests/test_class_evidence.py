"""An explicit class convention binds each new test to a module and a full-build report."""
from collections import Counter
from pathlib import Path
import sys
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_green_overlap
from verrun.core import Blocked, quality_checks
from verrun.evidence.inventory import MethodId


RULE = dict(root="tests", suffixes=["Test.py", "Checks.py"], check="UNITTEST", report="tests")


class ClassEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.fixture = case = test_green_overlap.GreenOverlapTest()
        self.addCleanup(case.doCleanups)
        case.green = self.green
        case.setUp()
        self.flow = flow = case.flow
        flow.cfg["quality"]["test_classes"] = [RULE.copy()]
        files = ["tests/RateTest.py", "tests/RateChecks.py", "tests/Setup.py"]
        flow.task.update(kind="feature", test_files=files)
        flow.data["edits"].update({path: "# fixture\n" for path in files})
        flow.data["policy_hash"] = flow.policy_hash()
        self.owners = ["RateTest"]

    def green(self, quality, task, workspace, evidence, before, edited, derived=None):
        self.fixture.calls.append(workspace)
        owners = ["Smoke"] + (self.owners if edited else [])
        body = "".join(f'<testcase classname="{owner}" name="checks"/>' for owner in owners)
        (workspace / "build").mkdir()
        (workspace / "build/tests.xml").write_text(
            f'<testsuite name="tests" tests="{len(owners)}" errors="0" failures="0">{body}</testsuite>')
        counts, _ = quality.collect(workspace, "build/tests.xml", evidence, "UNITTEST-tests")
        return [dict(gate="UNITTEST", passed=True, exit_code=0, reports={"tests": counts}, **counts)]

    def test_second_class_must_run_even_when_a_new_method_was_reported(self):
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*RateChecks.py") as failed:
            self.fixture.run_green(1)
        self.assertEqual(failed.exception.code, "missing_evidence")
        build, inventory = self.flow.data["gates"][-2:]
        self.assertTrue(build["passed"])
        self.assertNotIn("baseline_inventory", build)
        self.assertEqual(inventory["gate"], "TEST INVENTORY")
        self.assertFalse(inventory["passed"])
        self.assertIn(inventory["evidence"], str(failed.exception))
        self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.assertNotIn("verified_candidate", self.flow.data)

    def test_one_report_cannot_cover_two_files_with_the_same_class(self):
        from verrun import class_evidence
        rules = [RULE, dict(RULE, root="more")]
        task = dict(kind="feature", verification="green", test_files=["tests/RateTest.py", "more/RateTest.py"])
        with self.assertRaisesRegex(Blocked, "Ambiguous test class"):
            class_evidence.expected(rules, task, {})

    def test_without_a_declared_convention_the_general_new_method_check_still_applies(self):
        self.flow.cfg["quality"].pop("test_classes")
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        record = self.fixture.run_green(1)
        self.assertEqual(record["baseline_inventory"]["new_test_methods"], 1)
        self.owners = []
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*new test method") as failed:
            self.fixture.run_green(2)
        self.assertEqual(failed.exception.code, "missing_evidence")

    def test_helper_needs_no_test_and_nested_class_counts_but_replay_needs_proof(self):
        self.owners.append("RateChecks$Nested")
        self.fixture.run_green(1)
        self.fixture.run_green(1)
        self.assertEqual(len(self.fixture.calls), 2)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        path = self.flow.state.directory / checkpoint["records"][0]["evidence"] / "baseline-inventory/class-methods.json"
        self.assertTrue(path.is_file())
        path.unlink()
        with self.assertRaisesRegex(Blocked, "manifest is incomplete"):
            self.fixture.run_green(1)
        checkpoint["evidence"].pop(path.relative_to(self.flow.state.directory).as_posix())
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            self.fixture.run_green(1)
        self.assertEqual(len(self.fixture.calls), 2)

    def test_report_group_module_package_and_new_identity_all_matter(self):
        from verrun import class_evidence
        rule = dict(RULE, root="shop/src/test/kotlin", module="shop", suffixes=["IT.kt"])
        path = "shop/src/test/kotlin/orders/OrderIT.kt"
        task = dict(kind="feature", verification="red", test_files=[path])
        required = class_evidence.expected([rule], task, {})
        self.assertEqual(len(required), 1)
        method = MethodId("shop", "orders.OrderIT", "testCheckout")
        correct = {"UNITTEST-tests": Counter({method: 1})}
        self.assertTrue(class_evidence.confirmed(required, {}, correct))
        self.assertFalse(class_evidence.expected([rule], task, {path: {"kind": "F"}}))
        for group, module, owner in [("OTHER-tests", "shop", "orders.OrderIT"),
                                     ("UNITTEST-tests", "stock", "orders.OrderIT"),
                                     ("UNITTEST-tests", "", "orders.OrderIT"),
                                     ("UNITTEST-tests", "shop", "other.OrderIT")]:
            with self.subTest(group=group, module=module, owner=owner):
                wrong = {group: Counter({MethodId(module, owner, "testCheckout"): 1})}
                self.assertFalse(class_evidence.confirmed(required, {}, wrong))
        previous = {"OTHER-tests": Counter({method: 1})}
        self.assertFalse(class_evidence.confirmed(required, previous, correct))

    def test_only_exact_configured_reports_and_literal_paths_are_accepted(self):
        fixture = Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml"
        for overrides in [{}, {"check": "UNKNOWN"}, {"report": "missing"}, {"suffixes": ["*.py"]},
                          {"root": "../tests"}, {"module": "wrong"}, {"report": ["tests"]}, {"extra": True}]:
            with self.subTest(overrides=overrides):
                quality = tomllib.loads(fixture.read_text())["quality"]
                quality["test_classes"] = [{**RULE, **overrides}]
                if overrides:
                    with self.assertRaises(Blocked):
                        quality_checks(quality)
                else:
                    quality_checks(quality)


class ScopeClassTest(unittest.TestCase):
    def setUp(self):
        import test_verrun
        fixture = test_verrun.WorkflowTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.flow = flow = fixture.flow
        flow.task["kind"] = "feature"
        self.rules = flow.cfg["quality"]["test_classes"] = [
            dict(root=m + "/src/test/kotlin", check="MAVEN-JAVA-21", suffixes=["Test.kt"], report=m)
            for m in ("shop-dsl", "shop-functions")]
        self.files = [r["root"] + "/pkg/OrderTest.kt" for r in self.rules]
        self.proposed = list(self.files)
        invoke = flow.providers.invoke

        def reply(*args, **kwargs):
            answer = invoke(*args, **kwargs)
            if answer.data["stage"] == "refine":
                answer.data["refinement"].update(verification="green", test_files=self.proposed, red_suite=None)
            return answer
        flow.providers.invoke = reply

    def test_collision_stops_before_replacing_spec_or_starting_a_plan(self):
        flow = self.flow
        original = flow.spec_path.read_bytes()
        with self.assertRaisesRegex(Blocked, "Ambiguous test class pkg.OrderTest.*shop-dsl.*shop-functions"):
            flow.refine()
        self.assertEqual(flow.spec_path.read_bytes(), original)
        self.assertNotIn("pending_refinement", flow.data)
        self.assertNotIn("refinement", flow.data)
        self.assertEqual([c[0] for c in flow.providers.calls], ["refine"])
        self.assertEqual(flow.data["approvals"], {})

    def test_explicit_modules_distinguish_two_new_classes(self):
        for rule in self.rules:
            rule["module"] = rule["report"]
        self.flow.refine()
        self.assertEqual(self.flow.data["stage"], "REFINED")
        self.assertEqual({item.module for item in self.flow.required_test_classes()}, {"shop-dsl", "shop-functions"})

    def test_existing_file_is_not_a_second_new_class(self):
        existing = self.flow.root / self.files[1]
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text("class OrderTest\n")
        self.flow.refine()
        self.assertEqual([c.path for c in self.flow.required_test_classes()], self.files[:1])

    def test_expansion_cannot_create_a_collision_or_replace_approval(self):
        from copy import deepcopy
        from verrun import scope_requests
        self.proposed = self.files[:1]
        flow = self.flow
        flow.refine()
        flow.approve("baseline", lambda *args: True)
        before = deepcopy(flow.data)
        request = [{"path": self.files[1], "operation": "create_file", "reason": "Exercise both modules"}]
        with self.assertRaisesRegex(Blocked, "Ambiguous test class"):
            scope_requests.proposed(flow, request, [])
        self.assertEqual(flow.data, before)

    def test_preexisting_collision_is_inspectable_and_does_not_invalidate_approvals(self):
        from copy import deepcopy
        from unittest.mock import patch
        flow = self.flow
        with patch("verrun.class_evidence.expected", return_value=set()):
            flow.refine()
            flow.approve("baseline", lambda *args: True)
        approvals = deepcopy(flow.data["approvals"])
        self.assertTrue(approvals)
        flow.prepare(write=False)
        self.assertIn("Ambiguous test class", flow.scope_problem())
        with self.assertRaisesRegex(Blocked, "Ambiguous test class"):
            flow.advance()
        self.assertEqual([c[0] for c in flow.providers.calls], ["refine"])
        self.assertFalse(flow.data.get("stale"))
        self.assertEqual(flow.data["approvals"], approvals)

    def test_saved_refinement_is_checked_before_replacing_the_spec_on_resume(self):
        from unittest.mock import patch
        flow = self.flow
        original = flow.spec_path.read_bytes()
        with patch("verrun.class_evidence.expected", return_value=set()), \
                patch.object(flow, "finish_refinement", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                flow.refine()
        self.assertIn("pending_refinement", flow.data)
        with self.assertRaisesRegex(Blocked, "Ambiguous test class"):
            flow.prepare()
        self.assertEqual(flow.spec_path.read_bytes(), original)
        self.assertEqual(len(flow.providers.calls), 1)
        self.assertFalse(flow.data.get("stale"))
