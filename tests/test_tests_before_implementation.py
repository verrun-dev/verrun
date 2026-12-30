"""Compatibility with tasks refined before independent GREEN writers. On the legacy GREEN route the new tests run once before the implementation writer is called.

The run uses the [quality.red] command on the approved source with only the test changes. Its result is a fact for
the writers, the final reviewer and the views, never RED evidence, and it never stops the task. The workflow runs
with the fake providers of test_verrun and a Quality whose red and green return scripted records: no build tool,
model, network or provider CLI is used.
"""
from contextlib import redirect_stdout
import copy
import importlib
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun
from test_verrun import PROD_PATH, TEST_PATH, expected_test
from verrun import class_evidence, prompts, views
from verrun.evidence.inventory import MethodId
from verrun.core import Blocked
from verrun.quality import Quality, required
from verrun.workflow import TESTS_FIRST

MARK = "F041 tests-first:"
CONTEXT = "New tests on the approved source before implementation (engine fact)"
NO_RED = "the project has no [quality.red]"
NO_SUITE = "names no suite"
ENVIRONMENT = "a build environment failure was recognised"
SAME = "passed on the approved source with only the test changes"
OTHER_TEST = "shop-dsl/src/test/kotlin/U.kt"


def record(exit_code, tests, failures=(), errors=(), **extra):
    """One record as Quality.red returns it. Its passed is the RED verdict, which this run must not use."""
    details = [{"suite": "T", "test": name, "kind": kind, "type": "AssertionError", "message": "synthetic"}
               for kind, names in (("failure", failures), ("error", errors)) for name in names]
    return {"gate": "MAVEN-RED", "command": ["mvn", "-B", "test", "-Dtest=T"], "exit_code": exit_code,
            "tests": tests, "failures": len(failures), "errors": len(errors), "skipped": 0,
            "assertions": [*failures, *errors], "failure_details": details, "passed": False, **extra}


PASSED = record(0, 2)
FAILED = record(1, 3, failures=["test_x"], errors=["test_y"])
ACCEPTED = record(0, 2, passed=True, red_tests=[{"module": "shop-dsl", "suite": "T", "class": "T", "name": "kept"}])
RED_ACCEPTED = record(1, 2, failures=["redaction"], passed=True)


def line_with(text, needle):
    return next((line for line in str(text).splitlines() if needle in line), "")


class Runner(Quality):
    """Quality with scripted results: red returns a fresh copy of the next record, green passes every check."""

    def __init__(self, cfg, providers):
        super().__init__(cfg)
        self.providers, self.script, self.calls, self.write = providers, [], [], False

    def runtime_identity(self, cwd):
        return []

    def red(self, task, workspace, evidence):
        self.calls.append({"task": dict(task), "stages": [stage for stage, _, _ in self.providers.calls],
                           "production": (workspace / PROD_PATH).read_text(),
                           "test": (workspace / TEST_PATH).read_text()})
        found = self.script.pop(0) if self.script else PASSED
        if isinstance(found, Exception):
            raise found
        if self.write:
            (workspace / PROD_PATH).write_text("written by the check")
        (evidence / "MAVEN-RED.stdout.log").write_text("synthetic output")
        return [copy.deepcopy(found)]

    def green(self, task, workspace, evidence, before, edited):
        (evidence / "synthetic.stdout.log").write_text("synthetic GREEN output")
        records = [{"gate": f"DIFF-{number}", "passed": True} for number, _ in enumerate(sorted(edited), start=1)]
        for check in self.cfg["quality"]["checks"]:
            if required(check, task):
                groups = {label: {"tests": 1, "failures": 0, "errors": 0, "skipped": 0} for label in check["reports"]}
                records.append({"gate": check["name"], "passed": True, "exit_code": 0, "tests": len(groups),
                                "failures": 0, "errors": 0, "skipped": 0, "reports": groups, "expected_output": True})
        if task.get("verification") == "green":
            # Model the single method in the scripted test writer's proposal.
            added = ((workspace / TEST_PATH).read_text() == test_verrun.expected_test(task["id"])
                     and "fun redaction(" not in (before / TEST_PATH).read_text())
            records[-1]["baseline_inventory"] = {"new_test_methods": int(added), "reduced": []}
            if added:
                # Match the scripted writer with its own class and method, as a real build must.
                group = "MAVEN-JAVA-21-shop-dsl"
                item = class_evidence.RequiredClass(TEST_PATH, group, "shop-dsl", "T")
                class_evidence.record(evidence, [item], {}, {group: {MethodId("shop-dsl", "T", "redaction"): 1}})
        return records


class RouteProviders(test_verrun.FakeProviders):
    """The fake providers of test_verrun on a chosen route; every prompt is kept."""

    def __init__(self, verification):
        super().__init__()
        self.verification, self.prompts = verification, []

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        stage = result.data["stage"]
        self.prompts.append((stage, role, prompt))
        if stage == "refine":
            result.data["refinement"].update(verification=self.verification,
                                             red_suite="pkg.T" if self.verification == "red" else None)
        return result


class Fixture(unittest.TestCase):
    flow = test_verrun.WorkflowTest.flow
    git = test_verrun.WorkflowTest.git
    load = test_verrun.WorkflowTest.load
    confirm = test_verrun.WorkflowTest.confirm

    def setUp(self):
        test_verrun.WorkflowTest.setUp(self)

    def start(self, verification="green", script=(), red_rule=True):
        """A task run with the fake writers from its scope approval to the final approval."""
        if not red_rule:
            self.cfg["quality"]["red"] = {}
        self.providers = RouteProviders(verification)
        self.quality = Runner(self.cfg, self.providers)
        self.quality.script = list(script)
        flow = self.flow
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.data["prompt_context"] = 3  # saved tasks retain the original tests-first preview
            flow.approve("baseline", self.confirm)
            flow.advance()
            self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED", "fixture: the plan is reviewed")
            flow.approve("plan", self.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task runs on to the final approval")
        return flow

    def gates(self, flow, candidate=None):
        return [gate for gate in flow.data["gates"] if gate["gate"] == TESTS_FIRST
                and (candidate is None or gate.get("candidate") == candidate)]

    def only_gate(self, flow):
        found = self.gates(flow)
        self.assertEqual(len(found), 1, f"{MARK} exactly one {TESTS_FIRST} gate is recorded")
        return found[0]

    def kept(self, flow):
        return [item for checkpoint in flow.data.get("quality_checkpoints", {}).values()
                for item in checkpoint["records"] if item.get("gate") == TESTS_FIRST]

    def stages(self):
        return [stage for stage, _, _ in self.providers.calls]

    def prompt(self, stage):
        return next((text for found, _, text in self.providers.prompts if found == stage), "")

    def again(self, flow):
        with redirect_stdout(StringIO()):
            flow.tests_before_implementation()

    def final_summary(self, flow):
        bindings = []
        with redirect_stdout(StringIO()):
            flow.approve("final", lambda kind, binding: bindings.append(binding) or False)
        self.assertTrue(bindings, "fixture: the final approval is asked for")
        summary = views.approval_summary(flow, "final", bindings[-1])
        self.assertIsNotNone(summary, "fixture: the final approval can be explained")
        return str(summary)

    def shown(self, flow):
        info = views.status(flow)
        return info, views.status_text(info, views.technical(flow)), views.report_markdown(flow, info)


class RouteTest(Fixture):
    def test_a_task_on_the_red_route_makes_no_such_run(self):
        flow = self.start("red", [RED_ACCEPTED])
        self.assertEqual(self.gates(flow), [], f"{MARK} the RED route records no {TESTS_FIRST} gate")
        self.assertEqual(len(self.quality.calls), 1, f"{MARK} the command runs once, in RED_VERIFICATION")
        self.assertEqual(list(flow.state.directory.glob("preview-evidence-*")), [],
                         f"{MARK} the RED route leaves no evidence of a run before implementation")
        self.assertEqual(self.kept(flow), [], f"{MARK} and saves no such run")
        self.assertNotIn(CONTEXT, self.prompt("implement"), f"{MARK} the implementation writer is told nothing new")
        self.assertIsNone(flow.tests_first_fact(), f"{MARK} there is no fact on the RED route")

    def test_a_failed_run_does_not_stop_the_task(self):
        flow = self.start(script=[FAILED])
        gate = self.only_gate(flow)
        self.assertEqual((gate.get("outcome"), gate.get("passed")), ("failed", False), f"{MARK} the run failed")
        for key, value in (("command", FAILED["command"]), ("exit_code", 1), ("tests", 3), ("failures", 1),
                           ("errors", 1)):
            self.assertEqual(gate.get(key), value, f"{MARK} the gate keeps {key}")
        self.assertTrue(str(gate.get("evidence")).startswith("preview-evidence-"), f"{MARK} its own evidence folder")
        self.assertEqual(gate.get("not_passed"), ["test_x", "test_y"], f"{MARK} failed and erroring tests, once each")
        self.assertNotIn("RED", gate["gate"], f"{MARK} the gate name has no RED")
        self.assertNotIn("red_tests", gate, f"{MARK} the run adds nothing to red_tests")
        self.assertFalse(flow.data.get("red_tests"), f"{MARK} the task has no red_tests")
        self.assertEqual((gate.get("suite"), gate.get("suite_source")), ("T", "file"), f"{MARK} the suite of the file")
        self.assertEqual(len(self.quality.calls), 1, f"{MARK} the command ran once")
        run = self.quality.calls[0]
        self.assertEqual(run["task"].get("red_suite"), "T", f"{MARK} the command is given the suite")
        self.assertIn("tests", run["stages"], f"{MARK} the run comes after the test writer")
        self.assertNotIn("implement", run["stages"], f"{MARK} the run comes before the implementation writer")
        self.assertEqual((run["production"], run["test"]), ((self.root / PROD_PATH).read_text(), expected_test()),
                         f"{MARK} on the approved source with only the test changes")
        self.assertIn("implement", self.stages(), f"{MARK} the implementation writer is still called")
        prompt = self.prompt("implement")
        self.assertIn(CONTEXT, prompt, f"{MARK} the implement prompt has the fact under its own key")
        fact = line_with(prompt, "did not pass:")
        for name in ("test_x", "test_y"):
            self.assertIn(name, fact, f"{MARK} the fact line of the implement prompt names {name}")

    def test_a_passed_run_leaves_red_tests_empty(self):
        flow = self.start(script=[ACCEPTED])
        self.assertFalse(flow.data.get("red_tests"), f"{MARK} a passed run leaves red_tests empty or absent")
        gate = self.only_gate(flow)
        self.assertEqual((gate.get("outcome"), gate.get("passed")), ("passed", True), f"{MARK} the run passed")
        for key in ("red_tests", "assertions"):
            self.assertNotIn(key, gate, f"{MARK} the gate drops {key} of the RED record")
        for key in ("command", "exit_code", "tests", "failures", "errors", "evidence"):
            self.assertIn(key, gate, f"{MARK} the gate keeps {key}")
        self.assertFalse(any(item.get("red_tests") for item in flow.data["gates"]), f"{MARK} no gate holds red_tests")
        self.assertEqual([item["gate"] for item in flow.data["gates"] if "RED" in item["gate"]], [],
                         f"{MARK} no gate on the GREEN route is named RED")
        self.assertIn(CONTEXT, self.prompt("implement"), f"{MARK} the implement prompt has the fact")
        self.assertIn(SAME, self.prompt("implement"), f"{MARK} it says the new tests already pass")
        summary = flow.quality_summary()
        self.assertIn("full logs in green-evidence-", summary, f"{MARK} quality_summary still reads the GREEN run")
        self.assertIn(SAME, summary, f"{MARK} quality_summary gives the final reviewer the fact")
        self.assertIn(SAME, self.prompt("final-review"), f"{MARK} the final reviewer is told the fact")
        approval = self.final_summary(flow)
        self.assertNotIn("(RED)", approval, f"{MARK} the final approval counts no RED evidence")
        self.assertNotIn(TESTS_FIRST, approval, f"{MARK} the final approval checks leave the run out")

    def test_a_project_without_quality_red_records_why_the_run_was_left_out(self):
        flow = self.start(red_rule=False)
        gate = self.only_gate(flow)
        self.assertEqual((gate.get("outcome"), gate.get("passed")), ("not run", False), f"{MARK} the run was not made")
        self.assertIn(NO_RED, str(gate.get("reason")), f"{MARK} the gate says why")
        for key in ("candidate", "at"):
            self.assertIn(key, gate, f"{MARK} the not-run gate keeps {key}")
        self.assertEqual(self.quality.calls, [], f"{MARK} no command runs")
        self.assertIn("implement", self.stages(), f"{MARK} the implementation writer is still called")
        self.assertIn("not run: " + NO_RED, str(flow.tests_first_fact()), f"{MARK} the fact says why")


class NotRunTest(Fixture):
    def test_two_test_files_and_no_suite_are_not_run(self):
        flow = self.start()
        calls = len(self.quality.calls)
        flow.task["test_files"] = [TEST_PATH, OTHER_TEST]
        flow.task.pop("red_suite", None)
        self.again(flow)
        gate = self.gates(flow)[-1]
        self.assertEqual(gate.get("outcome"), "not run", f"{MARK} no suite is guessed")
        self.assertIn(NO_SUITE, str(gate.get("reason")), f"{MARK} the task names no suite")
        self.assertEqual(len(self.quality.calls), calls, f"{MARK} no command runs")

    def test_a_file_that_declares_a_package_gives_the_full_suite(self):
        flow = self.start()
        flow.task.pop("red_suite", None)
        flow.data["edits"][TEST_PATH] = "package pkg.shop\n\n" + flow.data["edits"][TEST_PATH]
        self.again(flow)
        self.assertEqual(self.quality.calls[-1]["task"].get("red_suite"), "pkg.shop.T",
                         f"{MARK} the command gets the dotted suite of the file")
        gate = self.gates(flow)[-1]
        self.assertEqual((gate.get("suite"), gate.get("suite_source")), ("pkg.shop.T", "file"),
                         f"{MARK} the gate stores the suite and where it came from")

    def test_a_missing_test_file_is_not_run(self):
        flow = self.start()
        calls = len(self.quality.calls)
        flow.task["test_files"] = ["shop-dsl/src/test/kotlin/Gone.kt"]
        flow.task.pop("red_suite", None)
        self.again(flow)
        gate = self.gates(flow)[-1]
        self.assertEqual(gate.get("outcome"), "not run", f"{MARK} a missing file is not guessed into a result")
        self.assertIn(NO_SUITE, str(gate.get("reason")), f"{MARK} the task names no suite")
        self.assertEqual(len(self.quality.calls), calls, f"{MARK} no command runs")

    def test_a_build_environment_failure_is_not_run(self):
        flow = self.start(script=[record(1, 0, environment_failure=True)])
        gate = self.only_gate(flow)
        self.assertEqual(gate.get("outcome"), "not run", f"{MARK} an environment failure is no test result")
        self.assertIn(ENVIRONMENT, str(gate.get("reason")), f"{MARK} the gate says why")
        self.assertIn("implement", self.stages(), f"{MARK} the implementation writer is still called")
        self.assertEqual(self.kept(flow), [], f"{MARK} a run not made is not saved")

    def test_a_blocked_command_is_not_run_and_does_not_stop_the_task(self):
        flow = self.start(script=[Blocked("RED needs Java 21")])
        gate = self.only_gate(flow)
        self.assertEqual(gate.get("outcome"), "not run", f"{MARK} a command that cannot start is not run")
        self.assertIn("Java 21", str(gate.get("reason")), f"{MARK} the gate keeps the reason")
        self.assertIn("implement", self.stages(), f"{MARK} the implementation writer is still called")
        self.assertEqual(self.kept(flow), [], f"{MARK} a run not made is not saved")

    def test_a_command_that_changes_the_candidate_still_stops(self):
        flow = self.start()
        self.quality.write = True
        with redirect_stdout(StringIO()), self.assertRaises(Blocked) as stopped:
            flow.tests_before_implementation()
        self.assertIn("changed candidate files", str(stopped.exception), f"{MARK} the integrity check still stops")
        self.assertEqual(self.gates(flow, flow.candidate_hash()), [], f"{MARK} no not-run gate hides it")

    def test_preview_explains_a_missing_kotlin_reference_without_accepting_it_as_red(self):
        from verrun.workflow import gate_line
        why = "Unresolved Kotlin reference at src/test/T.kt:12:26."
        flow = self.start(script=[record(1, 0, test_diagnostic=why)])
        gate = self.only_gate(flow)
        self.assertTrue(gate["no_report"])
        self.assertFalse(gate["passed"])
        self.assertEqual(self.kept(flow), [])
        status = views.tests_first_status(flow.data)
        for text in [gate_line(gate), flow.tests_first_fact(), views.tests_first_text(status)]:
            self.assertIn("No tests ran.", text)
            self.assertIn(why, text)
        self.assertIn("implement", self.stages())

    def test_optional_preview_cannot_call_skipped_tests_passed(self):
        from verrun.workflow import gate_line
        flow = self.start(script=[record(0, 3, skipped=1)])
        gate = self.only_gate(flow)
        self.assertEqual(gate["outcome"], "failed")
        self.assertFalse(gate["passed"])
        for text in (gate_line(gate), flow.tests_first_fact(), views.tests_first_text(views.tests_first_status(flow.data))):
            self.assertIn("1 skipped", text)
            self.assertNotIn("all 3 new tests", text)

    def test_a_run_without_a_test_report_fails_with_its_own_wording(self):
        flow = self.start(script=[record(1, 0)])
        gate = self.only_gate(flow)
        self.assertEqual(gate.get("outcome"), "failed", f"{MARK} a run without a report failed")
        self.assertIn("no test report", str(flow.tests_first_fact()), f"{MARK} the fact names the missing report")
        self.assertEqual(self.kept(flow), [], f"{MARK} a run without a report is not saved")
        self.assertIn("implement", self.stages(), f"{MARK} the implementation writer is still called")


class ReuseTest(Fixture):
    def reused(self, outcome, found):
        flow = self.start()
        self.quality.script = [found]
        calls = len(self.quality.calls)
        self.again(flow)
        self.again(flow)
        self.assertEqual(len(self.quality.calls), calls + 1, f"{MARK} an identical candidate runs once")
        self.assertIn("check:preview", flow.data.get("reused", []), f"{MARK} the reuse is recorded")
        current = self.gates(flow, flow.candidate_hash())
        self.assertEqual(len(current), 1, f"{MARK} one gate for the candidate")
        self.assertEqual(current[0].get("outcome"), outcome, f"{MARK} the saved result is the one reused")
        self.assertIn(flow.candidate_hash(), [item.get("candidate") for item in self.kept(flow)],
                      f"{MARK} the saved run belongs to the candidate")
        return flow

    def test_a_passed_run_is_reused(self):
        self.reused("passed", PASSED)

    def test_a_failed_run_is_reused_and_a_failed_red_is_still_not_saved(self):
        flow = self.reused("failed", FAILED)
        self.quality.script = [FAILED]
        saved = len(flow.data.get("quality_checkpoints", {}))
        with redirect_stdout(StringIO()):
            flow.quality_run("red")
        self.assertEqual(len(flow.data.get("quality_checkpoints", {})), saved, f"{MARK} a failed RED saves nothing")


class ViewsTest(Fixture):
    def test_status_and_report_show_a_passed_run(self):
        info, text, report = self.shown(self.start(script=[PASSED]))
        self.assertEqual((info.get("tests_before_implementation") or {}).get("outcome"), "passed", f"{MARK} status")
        self.assertIn("passed", line_with(text, "Tests first"), f"{MARK} verrun status shows the result")
        self.assertTrue(line_with(report, "New tests before implementation"), f"{MARK} verrun report shows it")

    def test_status_and_report_name_the_tests_of_a_failed_run(self):
        info, text, report = self.shown(self.start(script=[FAILED]))
        shown = info.get("tests_before_implementation") or {}
        self.assertEqual(shown.get("outcome"), "failed", f"{MARK} status gives the outcome")
        self.assertEqual(shown.get("not_passed"), ["test_x", "test_y"], f"{MARK} status names the tests")
        for name in ("test_x", "test_y"):
            self.assertIn(name, line_with(text, "Tests first"), f"{MARK} verrun status names {name}")
            self.assertIn(name, line_with(report, "New tests before implementation"), f"{MARK} verrun report names {name}")

    def test_status_and_report_say_why_a_run_was_not_made(self):
        info, text, report = self.shown(self.start(red_rule=False))
        self.assertEqual((info.get("tests_before_implementation") or {}).get("outcome"), "not run", f"{MARK} status")
        self.assertIn(NO_RED, line_with(text, "Tests first"), f"{MARK} verrun status says why")
        self.assertIn(NO_RED, line_with(report, "New tests before implementation"), f"{MARK} verrun report says why")

    def test_the_final_reviewer_gets_the_names_of_the_tests_that_did_not_pass(self):
        flow = self.start(script=[FAILED])
        for where, text in (("quality_summary", flow.quality_summary()), ("final-review prompt", self.prompt("final-review"))):
            line = line_with(text, "did not pass:")
            for name in ("test_x", "test_y"):
                self.assertIn(name, line, f"{MARK} the {where} names {name}")

    def test_a_fact_from_before_a_test_correction_is_not_given(self):
        flow = self.start(script=[FAILED])
        flow.data["tests_first_stale"] = True
        self.assertIsNone(flow.tests_first_fact(), f"{MARK} a stale result is no fact for the writers")
        info, text, report = self.shown(flow)
        self.assertTrue((info.get("tests_before_implementation") or {}).get("stale"), f"{MARK} status marks it stale")
        self.assertIn("before the test correction", line_with(text, "Tests first"), f"{MARK} verrun status says so")
        self.assertIn("before the test correction", line_with(report, "New tests before implementation"),
                      f"{MARK} verrun report says so")

    def test_a_state_without_the_run_still_loads(self):
        flow = self.start(script=[PASSED])
        flow.data["gates"] = [gate for gate in flow.data["gates"] if gate["gate"] != TESTS_FIRST]
        flow.data.pop("tests_first_stale", None)
        flow.state.save()
        self._flow = None
        flow = self.flow
        info, text, report = self.shown(flow)
        self.assertIsNone(info.get("tests_before_implementation"), f"{MARK} an older state has no such result")
        self.assertIsNone(flow.tests_first_fact(), f"{MARK} and no fact")
        self.assertTrue(text and report, f"{MARK} status and report load")
        import verrun.workflow  # noqa: F401 (views must load after workflow, without an import cycle)
        self.assertIs(importlib.reload(views), views, f"{MARK} verrun.views reloads after verrun.workflow")


class PromptTextTest(unittest.TestCase):
    def test_the_writer_and_the_final_reviewer_are_told_the_run_is_measured(self):
        implement = prompts.read("implement").casefold()
        self.assertIn("measured fact", implement, f"{MARK} implement.txt calls the run a measured fact")
        self.assertIn("before implementation", implement, f"{MARK} implement.txt names the run")
        final = prompts.read("final-review-test-route").casefold()
        self.assertIn("measured", final, f"{MARK} final-review-test-route.txt says the run is measured")
        self.assertIn("before implementation", final, f"{MARK} final-review-test-route.txt names the run")
        filled = prompts.fill("final-review-test-route", test_files=TEST_PATH)
        self.assertNotIn("$", filled, f"{MARK} final-review-test-route.txt has no new placeholder")


if __name__ == "__main__":
    unittest.main()
