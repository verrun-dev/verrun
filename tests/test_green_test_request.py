"""A GREEN compiler error and a developer request agree on one new test in one candidate."""
from pathlib import Path
from unittest.mock import patch
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verrun as legacy
from test_auto_run import AutoRun, NEW
from verrun import class_evidence, main
from verrun.evidence.inventory import MethodId
from verrun.workflow_steps import green_test_request as request

TEST = legacy.TEST_PATH.replace("T.kt", "Edge.kt")
BAD = legacy.expected_test().replace("class T", "class Edge").replace("value,", 'provide { "x" },')
GOOD = BAD.replace('provide { "x" }', 'provide { Token("x") }')
DIAG = f"[ERROR] /build/candidate/{TEST}: (3, 39) Argument type mismatch: String instead of Token"
OBJECTION = "The callback should return Token."
STAGES = ["refine", "tests", "implement", "correct"]


def failure(*lines):
    return {"gate": "MAVEN-JAVA-21", "command": ["mvn", "-B", "verify"], "exit_code": 1,
            "passed": False, "tests": 0, "errors": 0, "failures": 0, "failure_details": [],
            "baseline": {"passed": True}, "build_said": list(lines),
            "syntax_diagnostics": list(lines), "diagnostics_complete": True}


class GreenTestRequest(AutoRun):
    def dispute(self, *, lines=(DIAG,), mixed=False, sibling=False, missing_inventory=False):
        self.providers.detail.update(test_files=[TEST, legacy.TEST_PATH], verification="green", red_suite=None)
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data = result.data
            if data["stage"] == "tests":
                self.assertEqual(role, "test_writer")
                if self.providers.count("tests") == 1:
                    data["changes"] = [{"path": TEST, "before": "", "after": BAD}]
                else:
                    self.assertEqual((cwd / TEST).read_text(), BAD)
                    self.assertEqual((cwd / legacy.PROD_PATH).read_text(), "dirty original\n")
                    self.assertIn(OBJECTION, prompt)
                    self.assertNotIn("forged edit", prompt)
                    if not sibling:
                        data["changes"] = [{"path": TEST, "before": 'provide { "x" }',
                                            "after": 'provide { Token("x") }'}]
            elif data["stage"] == "correct":
                self.assertEqual(role, "developer")
                data.update(report=OBJECTION, verdict="SCOPE_REQUIRED",
                            scope_request=[{"operation": "update_existing_test", "path": TEST, "reason": OBJECTION}],
                            test_updates=[{"path": TEST, "before": BAD, "after": "forged edit",
                                           "phase": "before_green", "reason": OBJECTION}])
                if not mixed:
                    data["changes"] = []
            return result

        self.providers.invoke = invoke
        original_green = self.gates.green

        def green(task, workspace, evidence, before, edited):
            self.assertEqual((workspace / legacy.PROD_PATH).read_text(), "implemented\n")
            records = original_green(task, workspace, evidence, before, edited)
            if len(self.gates.calls) == 1:
                self.assertEqual((workspace / TEST).read_text(), BAD)
                return [failure(*lines), {"gate": "CONSUMERS", "passed": False,
                                          "reason": "MAVEN-JAVA-21 did not pass"}]
            self.assertEqual((workspace / TEST).read_text(), GOOD)
            if not missing_inventory:
                records[-1]["baseline_inventory"] = {"new_test_methods": 1, "reduced": []}
                group = "MAVEN-JAVA-21-shop-dsl"
                item = class_evidence.RequiredClass(TEST, group, "shop-dsl", "Edge")
                methods = {MethodId(item.module, item.owner, "redaction"): 1}
                class_evidence.record(evidence, [item], {}, {group: methods})
            return records

        self.gates.green = green

    def test_exact_java_type_error_and_complete_kotlin_diagnostics(self):
        path = "shop-dsl/src/test/java/Edge.java"
        line = f"[ERROR] /build/candidate/{path}:[1,12] incompatible types: String cannot be converted to Token"
        self.assertTrue(request.type_errors(failure(line), path, 'Token t = "x";'))
        self.assertFalse(request.type_errors(failure(line), path, ""))
        self.assertTrue(request.type_errors(failure(DIAG, DIAG.replace("39", "40")), TEST, BAD))
        self.assertFalse(request.type_errors(failure(DIAG, line), TEST, BAD))

    def test_automatic_repair_keeps_production_rebuilds_and_reviews(self):
        self.dispute()
        code, output = self.auto(*NEW, "--max-calls", "6")
        state = self.state()
        self.assertEqual((code, state["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), STAGES + ["tests", "final-review"])
        self.assertEqual(self.gates.calls, ["green", "green"])
        self.assertEqual(state["corrections"], 1)
        self.assertFalse(state.get("pending_scope") or state.get("scope_extensions"))
        self.assertEqual(self.questions, [])
        self.assertEqual(self.git("show", "verrun/F001:" + TEST), GOOD.strip())
        self.assertEqual(self.git("show", "verrun/F001:" + legacy.PROD_PATH), "implemented")

    def stopped(self, stages=STAGES, limit=6):
        code, output = self.auto(*NEW, "--max-calls", str(limit))
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), stages, output)
        self.assertFalse(self.committed())
        self.assertFalse(self.state().get("pending_scope"))
        self.assertEqual(self.state()["edits"], {TEST: BAD, legacy.PROD_PATH: "implemented\n"})

    def test_call_ceiling_includes_final_review(self):
        self.dispute()
        self.stopped(limit=5)
        checkpoint = self.state()
        self.assertEqual(checkpoint["round_check"], "green_test")
        self.assertEqual(self.auto("resume", "F001", "--auto", "--max-calls", "5")[0], main.STOPPED)
        self.assertEqual(self.stages(), STAGES)
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "6")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), STAGES + ["tests", "final-review"])
        self.assertNotIn("round_check", self.state())
        self.assertEqual(self.state()["corrections"], 1)

    def test_writer_cannot_touch_another_approved_file(self):
        self.dispute(sibling=True)
        self.stopped(STAGES + ["tests"])

    def test_no_reuse_of_stale_unverified_or_unrelated_evidence(self):
        self.dispute(mixed=True)
        self.stopped()
        flow = self.flow()
        data = flow.data
        data["stage"] = "IMPLEMENTATION"
        self.assertTrue(request.eligible(flow, TEST))
        self.assertFalse(request.eligible(flow, legacy.TEST_PATH))
        gate = next(g for g in data["gates"] if g.get("syntax_diagnostics"))
        for change in ({"candidate": "old"}, {"baseline": {}}, {"tests": 1}, {"skipped": 1},
                       {"diagnostics_complete": False}, {"exit_code": 0}, {"environment_failure": True},
                       {"command": ["other"]}, {"syntax_diagnostics": [DIAG.replace(TEST, legacy.TEST_PATH)]},
                       {"syntax_diagnostics": [DIAG.replace("(3, 39)", "(300, 39)")]},
                       {"syntax_diagnostics": [DIAG.replace("Argument type mismatch:", "Unresolved reference:")]}):
            with self.subTest(change=change), patch.dict(gate, change):
                self.assertFalse(request.eligible(flow, TEST))
        prior = dict(gate, evidence="green-evidence-earlier", failure_details=[{"test": "redaction"}])
        with patch.dict(data, {"gates": [prior, *data["gates"]]}):
            self.assertFalse(request.eligible(flow, TEST))
        with patch.dict(data["baseline"]["manifest"], {TEST: {"kind": "F"}}):
            self.assertFalse(request.eligible(flow, TEST))
        with patch.dict(data["edits"], {TEST: GOOD}):
            self.assertFalse(request.eligible(flow, TEST))
        with patch.dict(data, {"approvals": {}}):
            self.assertFalse(request.eligible(flow, TEST))
        for route in ("red", "preserve"):
            with patch.dict(flow.task, verification=route):
                self.assertFalse(request.eligible(flow, TEST))
        with patch.dict(data, {"gates": [*data["gates"], dict(gate, evidence="green-evidence-new", passed=True)]}):
            self.assertFalse(request.eligible(flow, TEST))

    def test_developer_cannot_include_edits(self):
        self.dispute(mixed=True)
        self.stopped()

    def test_whole_build_must_support_the_same_file(self):
        self.dispute(lines=(DIAG, DIAG.replace(TEST, legacy.PROD_PATH)))
        self.stopped()

    def test_repaired_test_still_needs_execution_evidence(self):
        self.dispute(missing_inventory=True)
        code, output = self.auto(*NEW, "--max-calls", "6")
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), STAGES + ["tests"], output)
        self.assertEqual(self.gates.calls, ["green", "green"])
        self.assertFalse(self.committed())


if __name__ == "__main__":
    unittest.main()
