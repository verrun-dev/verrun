"""GREEN corrections on synthetic test proposals and Maven records. No compiler or provider CLI."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_profiles import build_profile, has_test_syntax_error
from verrun.quality import build_said
from verrun.corrections import new_test_syntax
from verrun.core import Blocked, State, load_config
from verrun.workflow import LimitReached, Workflow


PROD = "shop-dsl/src/main/kotlin/Api.kt"
PYTHON = "shop-dsl/src/test/test_api.py"
OTHER = "shop-dsl/src/test/test_other.py"
IMPORT = "from future_api import new_call\n\ndef test_api():\n    assert new_call() == 3\n"
KOTLIN = "shop-dsl/src/test/kotlin/ApiTest.kt"
BROKEN = "class ApiTest {\n    @Test fun ok() = assertTrue(newCall()\n}\n"
FIXED = BROKEN.replace("newCall()", "newCall())")
JAVA = "shop-dsl/src/test/java/OtherTest.java"
JAVA_OK = "class OtherTest {\n    @Test void ok() { assertTrue(newCall()); }\n}\n"
PARSE = f"[ERROR] /build/candidate/{KOTLIN}: (2, 41) Expecting ')'"
SIGNATURE = f"[ERROR] /build/candidate/{KOTLIN}: (2, 34) No value passed for parameter 'size'"


def failure(*lines, **extra):
    return [{"gate": "MAVEN-JAVA-21", "command": ["mvn", "-B", "verify"], "exit_code": 1,
             "passed": False, "tests": 0, "failures": 0, "errors": 0, "failure_details": [],
             "build_said": list(lines), "diagnostics_complete": True, "baseline": {"passed": True}, **extra}]


def insert(path, content):
    return {"path": path, "content": content}


class GreenSyntaxRouting(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = load_config(Path(__file__).parent / "fixtures/maven-project/.verrun/verrun.toml", include_local=False)
        self.calls = []

    def start(self, proposals, *runs, empty_correction=False):
        task = {"id": "F001", "directory": "task", "verification": "green",
                "test_files": [item["path"] for item in proposals[0]], "implementation_files": [PROD]}
        if PYTHON in task["test_files"]:
            self.cfg["quality"]["checks"][0]["argv"] = [sys.executable, "-B", "-m", "unittest"]
        state = State(self.root / "task", task, "fast")
        state.data.update(stage="TEST_IMPLEMENTATION", baseline={"manifest": {}, "fingerprint": "approved"})
        flow = Workflow(self.root, self.cfg, task, state, None, None)
        checks = iter(runs)
        writes = iter(proposals)

        def invoke(stage, role, allowed, context, **options):
            self.calls.append(stage)
            if stage == "tests":
                return {"changes": next(writes)}
            if stage == "correct" and empty_correction:
                return flow.check_delivery({"changes": []}, "No change", {}, stage, allowed, {"path": "report.md"})
            return {"changes": [insert(PROD, stage + "\n")]}

        def build(stage):
            records = next(checks, [{"gate": "GREEN", "passed": True}])
            return [dict(record, candidate=flow.candidate_hash()) for record in records]

        flow.invoke = invoke
        flow.quality_run = Mock(side_effect=build)
        return flow

    def drive(self, flow, stop="FINAL_REVIEW"):
        for _ in range(12):
            if flow.data["stage"] == stop:
                return
            flow.implement(flow.data["stage"])
        self.fail("Unbounded correction loop")

    def test_new_python_test_retries_for_parser_and_compile_errors_before_implementation(self):
        flow = self.start([[insert(OTHER, IMPORT), insert(PYTHON, "def test_api(:\n    pass\n")],
                           [insert(PYTHON, "return 42\n")], [insert(PYTHON, IMPORT)]])
        self.drive(flow, stop="IMPLEMENTATION")
        self.assertEqual(self.calls.count("tests"), 3)
        self.assertEqual(self.calls.count("implement"), 0)
        self.assertEqual(flow.quality_run.call_count, 0)
        self.assertEqual(flow.data["red_corrections"], 2)
        self.assertEqual(flow.data["edits"], {OTHER: IMPORT, PYTHON: IMPORT})
        self.assertIn(f"{PYTHON}:1", flow.data["red_feedback"])
        self.assertIn("SyntaxError", flow.data["red_feedback"])

    def test_no_budget_for_invalid_python_never_starts_implementation(self):
        self.cfg["verrun"]["max_correction_iterations"] = 0
        flow = self.start([[insert(PYTHON, "return 42\n")]])
        with self.assertRaisesRegex(Blocked, "GREEN.*SyntaxError"):
            self.drive(flow)
        self.assertEqual(self.calls.count("implement"), 0)
        self.assertEqual(self.calls.count("tests"), 1)

    def test_missing_reports_after_parser_error_return_only_to_tester_and_keep_previous_correction(self):
        flow = self.start([[insert(KOTLIN, BROKEN), insert(JAVA, JAVA_OK)], [insert(KOTLIN, FIXED)]],
                          failure(SIGNATURE), failure(PARSE))
        self.drive(flow, stop="GREEN_VERIFICATION")
        self.drive(flow, stop="TEST_IMPLEMENTATION")
        self.assertEqual(flow.data["stage"], "TEST_IMPLEMENTATION")
        self.assertNotIn("green_correction", flow.data)
        self.assertIn(KOTLIN, flow.data["correction_reason"])
        self.assertNotIn("final review", flow.data["correction_reason"])
        self.drive(flow)
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        self.assertEqual(self.calls.count("correct"), 1)
        self.assertEqual(self.calls.count("tests"), 2)
        self.assertEqual(flow.data["corrections"], 2)
        self.assertEqual(flow.data["edits"], {PROD: "correct\n", KOTLIN: FIXED, JAVA: JAVA_OK})
        self.assertEqual(flow.quality_run.call_count, 3)
        self.assertEqual([entry["reason_code"] for entry in flow.data["correction_history"]],
                         ["green_failure", "syntax"])

    def test_mixed_failure_names_only_candidate_created_files_and_keeps_the_developer(self):
        sibling = self.root / JAVA
        sibling.parent.mkdir(parents=True)
        sibling.write_text("// original\n")
        details = [{"suite": suite, "test": "count", "type": "AssertionError", "message": message}
                   for suite, message in (("ApiTest", "0 != 2"), ("PreviousLifecycleTest", "1 != 3"))]
        flow = self.start([[insert(KOTLIN, FIXED), insert(JAVA, "// original\n" + JAVA_OK)]],
                          failure(tests=31, failures=2, failure_details=details))
        flow.data["baseline"]["manifest"][JAVA] = {"kind": "F"}
        flow.invoke = Mock(wraps=flow.invoke)
        self.drive(flow)
        self.assertEqual(self.calls, ["tests", "implement", "correct"])
        first, correction = flow.invoke.call_args_list[-2:]
        self.assertNotIn("Tests created by this task", first.args[3])
        self.assertEqual(correction.args[1:3], ("developer", [PROD]))
        hint = correction.args[3]["Tests created by this task"]
        self.assertIn(KOTLIN, hint)
        self.assertNotIn(JAVA, hint)
        self.assertIn("update_existing_test", hint)
        self.assertNotIn("A failing test may itself be wrong", correction.args[3])
        self.assertEqual(flow.data["edits"][KOTLIN], FIXED)

    def test_an_existing_test_gets_no_candidate_only_hint(self):
        sibling = self.root / JAVA
        sibling.parent.mkdir(parents=True)
        sibling.write_text("// original\n")
        flow = self.start([[insert(JAVA, "// original\n" + JAVA_OK)]], failure(SIGNATURE))
        flow.data["baseline"]["manifest"][JAVA] = {"kind": "F"}
        flow.invoke = Mock(wraps=flow.invoke)
        self.drive(flow)
        self.assertEqual(self.calls, ["tests", "implement", "correct"])
        self.assertNotIn("Tests created by this task", flow.invoke.call_args_list[-1].args[3])

    def test_wrong_production_signature_at_a_test_line_stays_with_the_developer(self):
        flow = self.start([[insert(KOTLIN, FIXED)]], failure(SIGNATURE))
        self.drive(flow)
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        self.assertEqual(self.calls.count("correct"), 1)
        self.assertEqual(self.calls.count("tests"), 1)
        self.assertEqual(flow.data["edits"][KOTLIN], FIXED)

    def test_syntax_only_retry_keeps_additions_in_existing_sibling_files(self):
        for path, bad, fixed, sibling in ((PYTHON, "return 1\n", IMPORT, OTHER), (KOTLIN, BROKEN, FIXED, JAVA)):
            with self.subTest(path=path):
                self.setUp()
                before = "# original\n" if path == PYTHON else "// original\n"
                contents = before + (IMPORT if path == PYTHON else JAVA_OK)
                source = self.root / sibling
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(before)
                builds = [] if path == PYTHON else [failure(PARSE)]
                flow = self.start([[insert(path, bad), insert(sibling, contents)], [insert(path, fixed)]], *builds)
                flow.data["baseline"]["manifest"][sibling] = {"kind": "F"}
                self.drive(flow)
                self.assertEqual(flow.data["edits"].get(sibling), contents)
                self.assertEqual(source.read_text(), before)

    def test_diagnostic_does_not_turn_a_valid_java_continuation_into_a_test_failure(self):
        for source in ("    void ok()\n    {\n    }", "    void ok() { a()\n        .b(); }",
                       "    // missing()\n    }"):
            column = source.index("\n") + 1
            record = failure(f"[ERROR] {JAVA}:[2,{column}] ';' expected")[0]
            self.assertFalse(has_test_syntax_error(record, {JAVA: "class Test {\n" + source + "\n}"}))
        summary = "[ERROR] Failed to execute goal a:b:test-compile on project X: Compilation failure: unresolved name"
        self.assertFalse(has_test_syntax_error(failure(PARSE, summary)[0], {KOTLIN: BROKEN}))

    def test_maven_empty_information_and_warning_lines_do_not_mask_compiler_locations(self):
        profile = build_profile(["mvn", "test"])
        for location in (PARSE, f"[ERROR] /build/candidate/{JAVA}:[2,37] ';' expected"):
            output = f"[INFO]   \n{location}\n[INFO]"
            self.assertEqual(profile.syntax_diagnostics([output, "[WARNING] \n[WARNING]"]), [location])
            for unexpected in ("[INFO]suffix", "[WARNING]suffix", "unknown", "[ERROR] unresolved reference"):
                self.assertEqual(profile.syntax_diagnostics([output, unexpected]), [])

    def test_filtered_compiler_error_on_other_stream_disqualifies_summary(self):
        command = ["mvn", "verify"]
        profile = build_profile(command)
        run = SimpleNamespace(stdout="[INFO] compiling\n" + PARSE, stderr="")
        summary = build_said(command, (), run)
        self.assertTrue(profile.complete_diagnostics(run, summary))
        run.stderr = "e: /build/candidate/src/main/Rate.kt:2:45 Unresolved reference: tax"
        self.assertEqual(build_said(command, (), run), summary)
        self.assertFalse(profile.complete_diagnostics(run, summary))

    def test_complete_diagnostics_before_clipping_keep_kotlin_identifiers(self):
        profile = build_profile(["mvn"])
        output = "[WARNING] deprecated API\n" + (PARSE + "\n") * 6 + "[ERROR] -> [Help 1]"
        lines = profile.syntax_diagnostics([output, "Picked up JAVA_TOOL_OPTIONS: -Xmx128m"])
        self.assertEqual(lines, [PARSE])
        test = BROKEN.replace("ok()", "`rejects blank key`()")
        self.assertTrue(has_test_syntax_error(failure(*lines)[0], {KOTLIN: test}))
        self.assertEqual(profile.syntax_diagnostics([output, "e: production error"]), [])
        self.assertFalse(has_test_syntax_error(failure(*lines, SIGNATURE)[0], {KOTLIN: test}))

    def test_standard_maven_footer_does_not_hide_a_second_error(self):
        profile = build_profile(["mvn"])
        output = f"""[ERROR] COMPILATION ERROR :
{PARSE}
[ERROR] 1 error
[INFO] BUILD FAILURE
[ERROR] Failed to execute goal a:b:test-compile (default-testCompile) on project shop: Compilation failure:
{PARSE}
[ERROR] -> [Help 1]
[ERROR]
[ERROR] To see the full stack trace of the errors, re-run Maven with the -e switch.
[ERROR] Re-run Maven using the -X switch to enable full debug logging.
[ERROR]
[ERROR] For more information about the errors and possible solutions, please read the following articles:
[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/MojoFailureException"""
        lines = profile.syntax_diagnostics([output])
        self.assertEqual(lines, [PARSE])
        self.assertTrue(has_test_syntax_error(failure(*lines)[0], {KOTLIN: BROKEN}))
        for other in ("[ERROR] another failure", "[ERROR] 1 error: unresolved", "[ERROR] To see the full stack trace X"):
            self.assertEqual(profile.syntax_diagnostics([output, other]), [])
        self.assertFalse(has_test_syntax_error(failure(*profile.syntax_diagnostics([output, SIGNATURE]))[0],
                                               {KOTLIN: BROKEN}))

    def test_only_a_proven_pytest_interpreter_gets_python_preflight(self):
        flow = self.start([[insert(PYTHON, "return 42\n")]])
        flow.data["edits"][PYTHON] = "return 42\n"
        runner = self.root / "pytest"
        runner.write_text(f"#!{sys.executable}\nraise AssertionError('never execute this launcher')\n")
        runner.chmod(0o755)
        flow.quality = SimpleNamespace(execution=SimpleNamespace(isolated=True, commands=[str(self.root)]))
        check = self.cfg["quality"]["checks"][0]
        for program in ("pytest", sys.executable):
            check["argv"][0] = program
            with self.subTest(program=program), self.assertRaisesRegex(Blocked, "SyntaxError"):
                flow.require_green_test_syntax()
        check["argv"][0] = "pytest"
        self.cfg["quality"]["checks"].append({**check, "argv": ["/missing/python"]})
        flow.require_green_test_syntax()
        self.cfg["quality"]["checks"].pop()
        for unknown in ("#!/usr/bin/env python", "#!/missing/python", "#!/bin/sh"):
            runner.write_text(unknown + "\n")
            flow.require_green_test_syntax()

    def test_signature_exception_does_not_let_an_empty_fix_rewrite_tests(self):
        error = {"suite": "ApiTest", "test": "ok", "type": "TypeError", "message": "missing argument"}
        flow = self.start([[insert(KOTLIN, FIXED)]], failure(tests=1, errors=1, failure_details=[error]),
                          empty_correction=True)
        self.drive(flow, "IMPLEMENTATION")
        self.drive(flow, "GREEN_VERIFICATION")
        self.drive(flow, "IMPLEMENTATION")
        self.assertNotIn("test_failures", flow.data)
        with self.assertRaisesRegex(Blocked, "proposed no file changes"):
            self.drive(flow)

    def test_isolated_python_preflight_requires_same_executable(self):
        flow = self.start([[insert(PYTHON, "return 42\n")]])
        flow.data["edits"][PYTHON] = "return 42\n"
        executable = Path(sys.executable)
        self.cfg["quality"]["checks"][0]["argv"][0] = executable.name
        flow.quality = SimpleNamespace(execution=SimpleNamespace(isolated=True, commands=[str(executable.parent)]))
        with self.assertRaisesRegex(Blocked, "SyntaxError"):
            flow.require_green_test_syntax()
        flow.quality.execution.commands = [str(self.root)]
        flow.require_green_test_syntax()

    def test_environment_failure_never_goes_to_either_writer(self):
        flow = self.start([[insert(KOTLIN, BROKEN)]], failure(PARSE, environment_failure=True))
        with self.assertRaisesRegex(Blocked, "environment"):
            self.drive(flow)
        self.assertEqual(flow.data["corrections"], 0)
        self.assertEqual(self.calls.count("correct"), 0)
        self.assertEqual(self.calls.count("tests"), 1)

    def test_empty_correction_after_mixed_diagnostics_never_hands_over_the_tests(self):
        flow = self.start([[insert(KOTLIN, BROKEN)]], failure(PARSE, SIGNATURE), empty_correction=True)
        with self.assertRaisesRegex(Blocked, "proposed no file changes"):
            self.drive(flow)
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        self.assertEqual(flow.data["corrections"], 1)
        self.assertEqual(self.calls.count("correct"), 1)
        self.assertEqual(self.calls.count("tests"), 1)
        self.assertIn(SIGNATURE, flow.data["correction_reason"])
        self.assertIn("green_correction", flow.data)

    def test_parser_error_never_borrows_from_another_budget(self):
        self.cfg["verrun"]["max_correction_iterations"] = 1
        flow = self.start([[insert(KOTLIN, BROKEN)]], failure(SIGNATURE), failure(PARSE))
        with self.assertRaisesRegex(Blocked, "Correction limit reached"):
            self.drive(flow)
        self.assertEqual(flow.data["corrections"], 1)
        self.assertEqual(self.calls.count("correct"), 1)
        self.assertEqual(self.calls.count("tests"), 1)

    def test_compiler_location_needs_matching_source_and_no_conflicting_diagnostic(self):
        java = f"[ERROR] /build/candidate/{JAVA}:[2,44] ';' expected"
        files = {KOTLIN: BROKEN, JAVA: JAVA_OK.replace(";", "")}
        self.assertTrue(has_test_syntax_error(failure(PARSE, java)[0], files))
        for line in (SIGNATURE, PARSE.replace("Expecting ')'", "Unresolved reference: newCall"),
                     PARSE.replace(KOTLIN, "shop-dsl/src/test/kotlin/Existing.kt"), PARSE.replace(KOTLIN, PROD),
                     PARSE.replace("(2, 41)", "(20, 41)"), PARSE.replace(KOTLIN, f"other/{KOTLIN}")):
            with self.subTest(line=line):
                self.assertFalse(has_test_syntax_error(failure(PARSE, line)[0], files))
        self.assertFalse(has_test_syntax_error(failure(PARSE)[0], {KOTLIN: FIXED + '// (\nval example = "("\n'}))
        self.assertFalse(has_test_syntax_error(failure(java)[0], {JAVA: JAVA_OK}))
        self.assertFalse(has_test_syntax_error(failure(PARSE, command=["other"])[0], files))

    def test_existing_test_and_unrecognised_interpreter_defer_to_the_build(self):
        flow = self.start([[insert(PYTHON, "return 42\n")]])
        flow.data["edits"] = {PYTHON: "return 42\n"}
        flow.data["baseline"]["manifest"][PYTHON] = {"kind": "F"}
        flow.require_green_test_syntax()
        flow.data["baseline"]["manifest"].clear()
        self.cfg["quality"]["checks"][0]["argv"] = ["/missing/interpreter"]
        flow.require_green_test_syntax()

    def test_unverified_or_truncated_evidence_never_authorises_a_test_correction(self):
        flow = self.start([[insert(KOTLIN, BROKEN)]])
        self.drive(flow, "GREEN_VERIFICATION")
        record = failure(PARSE, candidate=flow.candidate_hash())[0]
        self.assertTrue(new_test_syntax(flow, [record]))
        for extra in ({"candidate": "old"}, {"baseline": {}}, {"tests": 1}, {"exit_code": 0},
                      {"diagnostics_complete": False},
                      {"build_said": [PARSE] * 5}, {"build_said": [PARSE, "[ERROR] " + "x" * 600]}):
            with self.subTest(keys=list(extra)):
                self.assertFalse(new_test_syntax(flow, [{**record, **extra}]))
        self.assertFalse(new_test_syntax(flow, [record, record]))
        flow.data["baseline"]["manifest"][KOTLIN] = {"kind": "F"}
        self.assertFalse(new_test_syntax(flow, [record]))

    def test_call_limit_stops_before_charging_a_test_correction_that_cannot_fit(self):
        flow = self.start([[insert(KOTLIN, BROKEN)]], failure(PARSE))
        self.drive(flow, "GREEN_VERIFICATION")
        flow.call_limit = 1
        with self.assertRaises(LimitReached):
            self.drive(flow)
        self.assertEqual(flow.data["stage"], "GREEN_VERIFICATION")
        self.assertEqual(flow.data["corrections"], 0)
        self.assertEqual(self.calls, ["tests", "implement"])

    def test_java_and_kotlin_maven_footer_diagnostics_and_safety_boundaries(self):
        from verrun.build_profiles import build_profile, maven_could_not_fetch
        profile = build_profile(["mvn", "test"])
        java_line = f"[ERROR] /build/candidate/{JAVA}:[2,44] ';' expected"
        kotlin_line = f"[ERROR] /build/candidate/{KOTLIN}:(2, 41) Expecting ')'"
        java_out = "\n".join([
            "[ERROR] COMPILATION ERROR :",
            java_line,
            "[ERROR] 1 error",
            "[ERROR] -> [Help 1]",
            "[ERROR] For more information about the errors and possible solutions, please read the following articles:",
            "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/CompilationFailureException",
        ])
        kotlin_out = "\n".join([
            "[ERROR] Failed to execute goal org.jetbrains.kotlin:kotlin-maven-plugin:2.0.0:test-compile (test-compile) on project shop: Compilation failure",
            kotlin_line,
            "[ERROR] -> [Help 1]",
            "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/MojoFailureException",
        ])
        java_files = {JAVA: JAVA_OK.replace(";", "")}
        kt_files = {KOTLIN: BROKEN}
        java_diag = profile.syntax_diagnostics([java_out, ""])
        self.assertEqual(java_diag, [java_line])
        self.assertTrue(has_test_syntax_error({"command": ["mvn", "test"], "build_said": java_diag}, java_files))
        kt_diag = profile.syntax_diagnostics([kotlin_out, ""])
        self.assertEqual(kt_diag, [kotlin_line])
        self.assertTrue(has_test_syntax_error({"command": ["mvn", "test"], "build_said": kt_diag}, kt_files))
        # Mixed production error in opposite stream must never route to test writer.
        prod_stderr = f"[ERROR] /build/candidate/{PROD}:[1,1] cannot find symbol"
        mixed_diag = profile.syntax_diagnostics([java_out, prod_stderr])
        self.assertFalse(has_test_syntax_error({"command": ["mvn", "test"], "build_said": mixed_diag}, java_files))
        # Truncated or semantic error must not route to test writer.
        self.assertEqual(profile.syntax_diagnostics([java_out.replace(java_line, "[ERROR] " + "x" * 605), ""]), [])
        sem_out = java_out.replace("';' expected", "cannot find symbol")
        self.assertFalse(has_test_syntax_error(
            {"command": ["mvn", "test"], "build_said": profile.syntax_diagnostics([sem_out, ""])}, java_files))
        # Dependency resolution failure is an environment failure, never syntax.
        env_out = "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/DependencyResolutionException\n"
        self.assertEqual(profile.syntax_diagnostics([env_out, ""]), [])
        self.assertTrue(maven_could_not_fetch(env_out, ""))
