"""Concrete compiler evidence can avoid a developer round. No project build or model process."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verrun as legacy
from test_auto_run import AutoRun, NEW
from test_green_test_request import TEST, failure
from verrun import class_evidence, main
from verrun.build_profiles import build_profile
from verrun.evidence.inventory import MethodId
from verrun.workflow_steps import green_test_request

BAD = legacy.expected_test().replace("class T {", 'class Edge {\n    val count: Int = if (true) 1 else "x"')
GOOD = BAD.replace('else "x"', 'else 2')
COLUMN = BAD.splitlines()[1].index('"x"') + 1
WHY = "Type mismatch: inferred type is String but Int was expected"
LINE = f"[ERROR] /build/candidate/{TEST}: (2, {COLUMN}) {WHY}"


class CompilerRoute(AutoRun):
    def compile_error(self, *, sibling=False, diagnostic=LINE):
        self.providers.detail.update(test_files=[TEST, legacy.TEST_PATH], verification="green", red_suite=None)
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            item = result.data
            if item["stage"] == "tests":
                self.assertEqual(role, "test_writer")
                if self.providers.count("tests") == 1:
                    item["changes"] = [{"path": TEST, "before": "", "after": BAD}]
                else:
                    self.assertEqual((cwd / TEST).read_text(), BAD)
                    self.assertEqual((cwd / legacy.PROD_PATH).read_text(), "dirty original\n")
                    self.assertIn(f"{TEST}:2:{COLUMN}", prompt)
                    self.assertIn(WHY, prompt)
                    self.assertNotIn("/build/candidate/", prompt)
                    if not sibling:
                        item["changes"] = [{"path": TEST, "before": 'else "x"', "after": "else 2"}]
            if item["stage"] == "final-review" and diagnostic == LINE:
                self.assertIn("weakened assertions", prompt)
            return result

        self.providers.invoke = invoke
        original_green = self.gates.green

        def green(task, workspace, evidence, before, edited):
            records = original_green(task, workspace, evidence, before, edited)
            if len(self.gates.calls) == 1:
                return [dict(failure(diagnostic), build_said=["clipped"]),
                        {"gate": "CONSUMERS", "passed": False, "reason": "MAVEN-JAVA-21 did not pass"}]
            records[-1]["baseline_inventory"] = {"new_test_methods": 1, "reduced": []}
            group = "MAVEN-JAVA-21-shop-dsl"
            item = class_evidence.RequiredClass(TEST, group, "shop-dsl", "Edge")
            class_evidence.record(evidence, [item], {}, {group: {MethodId(item.module, item.owner, "redaction"): 1}})
            return records

        self.gates.green = green

    def test_auto_returns_to_writer_for_one_round_and_rebuilds_before_review(self):
        self.compile_error()
        code, output = self.auto(*NEW, "--max-calls", "5")
        state = self.state()
        self.assertEqual((code, state["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "tests", "final-review"])
        self.assertEqual(self.gates.calls, ["green", "green"])
        self.assertEqual(state["corrections"], 1)
        self.assertEqual(state["correction_history"][-1]["compiler_test"], TEST)
        self.assertFalse(state.get("pending_scope") or state.get("scope_extensions"))
        self.assertEqual(self.questions, [])
        self.assertEqual(self.git("show", "verrun/F001:" + TEST), GOOD.strip())
        self.assertEqual(self.git("show", "verrun/F001:" + legacy.PROD_PATH), "implemented")

    def test_refuses_correction_when_review_does_not_fit(self):
        self.compile_error()
        code, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement"])
        self.assertEqual(self.state()["corrections"], 0)
        self.assertFalse(self.committed())

    def test_writer_may_not_edit_another_approved_test(self):
        self.compile_error(sibling=True)
        code, output = self.auto(*NEW)
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "tests"])
        self.assertEqual(self.state()["edits"], {TEST: BAD, legacy.PROD_PATH: "implemented\n"})
        self.assertFalse(self.committed())


class Evidence(unittest.TestCase):
    def flow(self, path=TEST, text=BAD):
        from types import SimpleNamespace
        return SimpleNamespace(
            task={"verification": "green", "test_files": [path]},
            data={"stage": "GREEN_VERIFICATION", "approvals": {"baseline": {}}, "gates": [],
                  "edits": {path: text, legacy.PROD_PATH: "implemented\n"}},
            candidate_hash=lambda: "current", new_test=lambda name: name == path,
            has_approval=lambda kind: kind == "baseline", planned=lambda: False,
            progress_tests=lambda: False, updated_paths=lambda: [])

    def gate(self, argv, out, err="", **changes):
        lines = build_profile(argv).syntax_diagnostics([out, err])
        return {**failure(*lines), "command": argv, "candidate": "current", "evidence": "green-evidence-1", **changes}

    def test_maven_javac_requires_proven_literal_not_a_production_call(self):
        path = "api/src/test/java/Test.java"
        text = '    int x = "forty";'
        message = "incompatible types: java.lang.String cannot be converted to int"
        line = f"[ERROR] /build/candidate/{path}:[1,13] {message}"
        gate = self.gate(["mvn", "-B", "verify"], line)
        result = green_test_request.direct(self.flow(path, text), [gate])
        self.assertEqual(str(result), f"{path}:1:13: {message}")
        for source in ("    int x = service.value();", "    int x = 12;", '    int x = "forty"; // comment',
                       '    int x = "forty" + call();', '/*\n' + text + '\n*/'):
            self.assertIsNone(green_test_request.direct(self.flow(path, source), [gate]))

    def test_typescript_standalone_compiler_accepts_exit_2_only_with_complete_local_evidence(self):
        path = "src/api.test.ts"
        flow = self.flow(path, 'const value: number = "x";')
        line = f"{path}(1,7): error TS2322: Type 'string' is not assignable to type 'number'."
        argv = ["yarn", "tsc", "--noEmit"]
        gate = self.gate(argv, line, exit_code=2, reports={})
        del gate["tests"]
        self.assertEqual(green_test_request.direct(flow, [gate]).path, path)
        for mutation in ({"reports": {"tests": {}}}, {"command": ["other"]}, {"exit_code": 3},
                         {"syntax_diagnostics": [line.replace("string", "number")]},
                         {"syntax_diagnostics": [line.replace("1,7", "1,8")]}):
            self.assertIsNone(green_test_request.direct(flow, [{**gate, **mutation}]))
        for other in ("unrelated build failure", line, "src/api.ts(2,4): error TS2322: missing"):
            self.assertIsNone(green_test_request.direct(flow, [self.gate(argv, line, other)]))

    def test_python_compiler_location_rechecked_without_persisting_quoted_source(self):
        path = "tests/test_api.py"
        argv = ["python3", "-m", "py_compile", path]
        source = "def test_api(:\n    pass\n"
        err = f'  File "/build/candidate/{path}", line 1\n    def test_api(:\n                 ^\nSyntaxError: invalid syntax'
        gate = self.gate(argv, "", err)
        self.assertNotIn("def test_api(", str(gate["syntax_diagnostics"]))
        result = green_test_request.direct(self.flow(path, source), [gate])
        self.assertEqual(str(result), f"{path}:1:14: SyntaxError")
        self.assertIsNone(green_test_request.direct(self.flow(path, source.replace("(:", "():")), [gate]))
        self.assertIsNone(green_test_request.direct(self.flow(path, source), [self.gate(argv, err, "another error")]))

    def test_stale_ambiguous_or_mixed_failure_stays_with_the_developer(self):
        flow = self.flow()
        gate = self.gate(["mvn"], LINE)
        self.assertEqual(green_test_request.direct(flow, [gate]).path, TEST)
        for change in ({"candidate": "old"}, {"evidence": "red-evidence-1"}, {"exit_code": 2},
                       {"failure_details": [{"type": "AssertionError"}]}, {"baseline": {}},
                       {"environment_failure": True}, {"production_compile_failure": True}, {"tests": 1},
                       {"skipped": 1}, {"diagnostics_complete": False}, {"command": ["other"]},
                       {"syntax_diagnostics": [LINE, LINE]}, {"syntax_diagnostics": []},
                       {"syntax_diagnostics": [LINE.replace("2,", "400,")]},
                       {"syntax_diagnostics": [LINE.replace(TEST, legacy.PROD_PATH)]},
                       {"syntax_diagnostics": [LINE.replace(WHY, "Unresolved reference: service")]},
                       {"syntax_diagnostics": [LINE.replace(WHY, "Argument type mismatch: String instead of Token")]}):
            with self.subTest(change=change):
                self.assertIsNone(green_test_request.direct(flow, [{**gate, **change}]))
        for change in ({"stage": "IMPLEMENTATION"}, {"pending_scope": {"path": TEST}}, {"stale": True},
                       {"auto_recheck": {"outcome": "pending", "candidate": "current"}}, {"approvals": {}},
                       {"gates": [{"passed": False, "failure_details": [{"type": "AssertionError"}]}]}):
            flow = self.flow()
            flow.data.update(change)
            self.assertIsNone(green_test_request.direct(flow, [gate]))
        for route in ("red", "preserve"):
            flow = self.flow()
            flow.task.update(verification=route)
            self.assertIsNone(green_test_request.direct(flow, [gate]))
        for change in ({"new_test": lambda path: False}, {"planned": lambda: True},
                       {"updated_paths": lambda: [TEST]}):
            flow = self.flow()
            vars(flow).update(change)
            self.assertIsNone(green_test_request.direct(flow, [gate]))
        self.assertIsNone(green_test_request.direct(self.flow(), [gate, gate]))

    def test_gradle_requires_the_specific_kotlin_test_task_and_module_and_full_footer(self):
        from test_gradle_compile import K, KOTLINC
        path = "services/orders/src/test/kotlin/shop/RateTest.kt"
        message = "Initializer type mismatch: expected 'kotlin.Int', actual 'kotlin.String'."
        line = f"e: file:///build/candidate/{path}:1:18 {message}"
        flow = self.flow(path, 'val count: Int = "x"')
        out, err = [s.replace(KOTLINC, line).replace("compileKotlin", "compileTestKotlin") for s in K]
        argv = ["./gradlew", "check"]
        gate = self.gate(argv, out, err)
        self.assertEqual(green_test_request.direct(flow, [gate]).path, path)
        for old, new in ((":orders:", ":other:"), ("compileTestKotlin", "compileKotlin"), ("src/test", "src/main")):
            bad = self.gate(argv, out.replace(old, new), err.replace(old, new))
            self.assertIsNone(green_test_request.direct(flow, [bad]))
        for mixed in (err + "additional diagnostic", err.split("* Try:")[0], line + "\n" + err):
            self.assertIsNone(green_test_request.direct(flow, [self.gate(argv, out, mixed)]))
