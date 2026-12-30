"""Exercise candidate verification with fresh reports from a synthetic build executor."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_execution import BuildPermit, LocalExecution, OPERATIONS, setup_digest
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.providers import ProcessFailure, ProcessResult
from verrun.quality import Quality
from verrun.rules import OWNER
from verrun.targeted_green import failure, selected_file
from verrun.workflow import Workflow


SOURCE = "src/calc.py"
TEST = "tests/test_calc.py"
FIXED = "value = 1\n"
FOCUSED = "TARGETED-GREEN"
MAVEN_UNAVAILABLE = (
    "[ERROR] Failed to execute goal on project calc: Could not resolve dependencies for project x:calc:jar:1: "
    "Could not transfer artifact x:tool:jar:1 from/to central: Connection refused -> [Help 1]"
)


class AccountedRedTest(unittest.TestCase):
    def test_only_complete_unambiguous_results_with_known_failures_are_actionable(self):
        from verrun.targeted_green import accounted_red
        first = {"module": "shop", "suite": "sum", "class": "Calc", "name": "one"}
        second = dict(first, name="two")
        foreign = dict(first, module="other")
        accepted = [first, second]
        failed = (first, "failure")
        fixed = (second, "passed")
        self.assertTrue(accounted_red(accepted, [fixed, failed, (foreign, "passed")], 1))
        self.assertFalse(accounted_red(accepted, [fixed, failed, (foreign, "failure")], 2))
        self.assertFalse(accounted_red(accepted, [fixed, (foreign, "failure")], 1))
        self.assertFalse(accounted_red(accepted, [fixed, failed], 2))
        self.assertFalse(accounted_red([first, first], [failed], 1))
        for status in ("error", "skipped", "unknown"):
            with self.subTest(status=status):
                self.assertFalse(accounted_red(accepted, [failed, (second, status)], 1))


class FocusedFixture(unittest.TestCase):
    existing = "value = 0\n"
    candidate = "regression = True\n"
    update = None

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        for name in (SOURCE, TEST):
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text(self.existing if name == TEST else "value = 0\n")
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001"}
        local = root / cfg["verrun"]["local_directory"]
        state = State(local / "F001", task)
        fingerprint, manifest = read_manifest(root, [SOURCE, TEST])
        baseline = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        state.data.update(baseline=baseline, task_hash="spec", stage="RED_VERIFICATION",
                          refinement=dict(outcome="ready", risk="low", verification="red", red_suite="test_calc",
                                          test_files=[TEST], implementation_files=[SOURCE]),
                          edits={TEST: self.existing if self.update else self.candidate})
        if self.update:
            state.data["refinement"]["test_updates"] = [self.update]
        self.permit = BuildPermit(root, task["id"], setup_digest(cfg), "command")
        self.execution = LocalExecution(root / "scratch")
        self.quality = Quality(cfg, root=root, task_id=task["id"], permit=self.permit, execution=self.execution)
        self.flow = Workflow(root, cfg, task, state, Mock(), self.quality)
        self.flow.diff_text = Mock(return_value="candidate diff")
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        self.approve()
        if self.update:
            self.flow.data["approvals"]["baseline"]["actor"] = OWNER
        state.save()
        self.enterContext(patch("verrun.workflow.identity", return_value=baseline))
        self.enterContext(patch.object(self.execution, "runtime_identity",
                                       return_value=[{"python3": [sys.executable, 1]}, {}]))
        self.enterContext(patch.object(self.execution, "run", side_effect=self.report))
        self.calls = []
        self.outcome = "passed"
        self.flow.implement("RED_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "IMPLEMENTATION")
        self.flow.data["edits"][SOURCE] = FIXED
        self.flow.data["stage"] = "GREEN_VERIFICATION"
        self.calls.clear()

    def approve(self):
        self.flow.data["approvals"]["baseline"] = {"binding": self.flow.approval_value("baseline")}

    def report(self, argv, cwd, *, label, **options):
        self.calls.append((label, cwd.name))
        if label == "mvn-version":
            return ProcessResult(argv, 0, 0, "Apache Maven", "")
        if label == "PREPARE":
            return ProcessResult(argv, 1, 0, "", "dependency cache unavailable")
        if label.startswith("DIFF-"):
            return ProcessResult(argv, 3 if self.outcome == "bad diff" else 0, 0, "", "")
        red = label == "TEST-RED"
        focused = label == FOCUSED
        if focused:
            self.assertEqual((cwd / SOURCE).read_text(), FIXED)
            self.assertEqual((cwd / TEST).read_text(), self.candidate)
            self.assertEqual(argv[-1], TEST)
            self.assertFalse((cwd / "build/red.xml").exists())
            if self.outcome == "compiler":
                return ProcessResult(argv, 1, 0, "", "compile failed")
            if self.outcome == "timeout":
                raise ProcessFailure("timeout", label)
            if self.outcome == "refused":
                raise Blocked("executor refused focused check")
            if self.outcome == "maven unavailable":
                return ProcessResult(argv, 1, 0, "", MAVEN_UNAVAILABLE)
            if self.outcome == "dotnet unavailable":
                return ProcessResult(argv, 1, 0, "", "error NU1301: Unable to load the service index")
        if label == "UNITTEST":
            self.assertFalse((cwd / "build/red.xml").exists(), "focused build output leaked into full GREEN")
        path = cwd / "build" / ("red.xml" if red or focused else "tests.xml")
        path.parent.mkdir(exist_ok=True)
        failure = red or (focused and self.outcome == "failure")
        error = focused and self.outcome == "error"
        if focused and self.outcome == "invalid":
            path.write_text("<testsuite")
        elif focused and self.outcome == "empty":
            path.write_text('<testsuite name="test_calc" tests="0" errors="0" failures="0"/>')
        else:
            problem = ('<failure type="AssertionError" message="[F001 regression] wrong sum"/>' if failure else
                       '<error type="RuntimeError" message="unexpected error"/>' if error else "")
            path.write_text(
                f'<testsuite name="test_calc" tests="2" errors="{int(error)}" failures="{int(failure)}">'
                '<testcase classname="Calc" name="test_existing"/>'
                f'<testcase classname="Calc" name="test_sum">{problem}</testcase></testsuite>')
        return ProcessResult(argv, int(red or error or (focused and self.outcome == "invalid")), 0, "", "")

    def automatic_regression(self, *, other_class=False):
        self.flow.auto = True
        self.flow.build_terminal = lambda: True
        self.flow.call_limit = 4
        self.flow.extra_allowed = lambda calls: calls == 1
        self.flow.data["model_calls"] = {"planned": {"final-review": 1}, "started": {}, "extra": 0}
        self.outcome = "failure"

        def run(argv, cwd, *, label, **options):
            result = self.report(argv, cwd, label=label, **options)
            if label == FOCUSED and self.outcome == "failure":
                if other_class:
                    report = cwd / "build/red.xml"
                    report.write_text(report.read_text().replace('classname="Calc"', 'classname="Other"'))
                return ProcessResult(argv, 1, 0, "", "")
            return result
        self.execution.run.side_effect = run


class UpdatedAssertionTest(FocusedFixture):
    existing = "def test_sum():\n    assert value == 0\n"
    candidate = 'def test_sum():\n    assert value == 1, "[F001 regression] wrong sum"\n'
    update = dict(path=TEST, before=existing.splitlines()[1], after=candidate.splitlines()[1],
                  reason="The required sum changed", phase="before_red")

    def setUp(self):
        super().setUp()
        self.assertEqual(self.flow.task["test_updates"], [self.update])
        self.assertEqual(self.flow.data["edits"][TEST], self.candidate)
        self.automatic_regression()

    def test_owner_approved_existing_red_can_return_to_developer_once(self):
        self.flow.implement("GREEN_VERIFICATION")
        data = self.flow.data
        self.assertEqual((data["stage"], data["corrections"]), ("IMPLEMENTATION", 1))
        self.assertTrue(self.flow.in_updated_tests(data["test_failures"]))
        self.assertEqual(data["edits"][TEST], self.candidate)
        self.assertFalse(data.get("verified_candidate"))
        data["stage"] = "GREEN_VERIFICATION"
        with self.assertRaisesRegex(Blocked, FOCUSED):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(data["corrections"], 1)

    def test_automatic_approval_cannot_authorize_retry_of_existing_assertion(self):
        self.flow.data["approvals"]["baseline"]["actor"] = "automatic"
        with self.assertRaisesRegex(Blocked, FOCUSED):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 0)

    def test_stale_approval_or_incomplete_failure_list_still_stops(self):
        record = dict(gate=FOCUSED, red_passed=0, failures=1, errors=0,
                      failure_details=[dict(suite="test_calc", test="Calc.test_sum")])
        with patch.dict(self.flow.data["approvals"]["baseline"], binding={}):
            self.assertFalse(self.flow.can_correct_focused(record))
        self.assertFalse(self.flow.can_correct_focused(dict(record, failures=2)))
        self.assertFalse(self.flow.can_correct_focused(dict(record, failures=2,
                                                            failure_details=record["failure_details"] * 2)))
        self.assertFalse(self.flow.can_correct_focused(dict(record, errors=1)))
        new_test = dict(suite="test_calc", test="Calc.test_new")
        self.assertFalse(self.flow.can_correct_focused(dict(record, failure_details=[new_test])))
        with patch.dict(self.flow.task, test_updates=[dict(self.update, after="other")]):
            self.assertFalse(self.flow.can_correct_focused(record))

    def test_unapproved_edit_never_reaches_correction(self):
        self.flow.data["edits"][TEST] = self.candidate.replace("== 1", "== 2")
        with self.assertRaisesRegex(Blocked, "approved test file"):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 0)
        self.assertFalse(self.calls)


class TargetedGreenTest(FocusedFixture):
    def test_auto_routes_only_the_original_assertions_to_one_bounded_correction(self):
        self.automatic_regression()
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "IMPLEMENTATION")
        self.assertEqual(self.flow.data["corrections"], 1)
        self.assertIn("test_sum", self.flow.data["correction_reason"])
        self.assertEqual([label for label, _ in self.calls], ["DIFF-1", "DIFF-2", FOCUSED])
        self.assertFalse(self.flow.data.get("verified_candidate"))
        self.assertNotIn("test_failures", self.flow.data)
        self.assertFalse(self.flow.providers.mock_calls)
        self.flow.data["stage"] = "GREEN_VERIFICATION"
        with self.assertRaisesRegex(Blocked, "TARGETED-GREEN"):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 1)

    def test_corrected_candidate_still_needs_full_green_negative_red_and_review(self):
        self.automatic_regression()
        self.flow.implement("GREEN_VERIFICATION")
        self.outcome = "passed"
        self.calls.clear()
        with patch(__name__ + ".FIXED", "value = 2\n"):
            self.flow.data["edits"][SOURCE] = FIXED
            self.flow.data["stage"] = "GREEN_VERIFICATION"
            self.flow.implement("GREEN_VERIFICATION")
        self.assertIn((FOCUSED, "targeted"), self.calls)
        self.assertIn(("UNITTEST", "candidate"), self.calls)
        self.assertIn(("TEST-RED", "negative"), self.calls)
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")
        self.assertNotIn("final", self.flow.data["approvals"])

    def mixed_build(self, *, red_is_integration=False):
        options = self.flow.cfg["quality"]
        options["integration_reports"] = ["build/integration.xml"]
        if red_is_integration:
            options["integration_reports"].append("build/red.xml")
        options["checks"][0]["reports"] = {"unit": "build/red.xml", "it": "build/integration.xml"}
        self.quality.permit = replace(self.permit, setup_digest=setup_digest(self.flow.cfg))
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        self.approve()
        self.mode = "regression"

        def together(argv, cwd, *, label, **options):
            result = self.report(argv, cwd, label=label, **options)
            if label != "UNITTEST":
                return result
            it = cwd / "build/integration.xml"
            it.write_text('<testsuite name="IT" tests="1" failures="0" errors="0"><testcase name="ok"/></testsuite>')
            report = cwd / "build/red.xml"
            (cwd / "build/tests.xml").rename(report)
            if cwd.name != "candidate" or self.mode == "clean":
                return result
            xml = report.read_text().replace('failures="0"', 'failures="1"').replace(
                'name="test_sum">', 'name="test_sum"><failure type="AssertionError" message="regression"/>')
            if self.mode == "other":
                xml = xml.replace('classname="Calc"', 'classname="Other"')
            if self.mode == "wrong type":
                xml = xml.replace("AssertionError", "OtherError")
            if self.mode == "skipped":
                xml = xml.replace('name="test_existing"/>', 'name="test_existing"><skipped/></testcase>')
            if self.mode == "conflict":
                it.write_text(report.read_text())
            if self.mode == "it also failed":
                it.write_text(xml)
            if self.mode == "missing":
                it.unlink()
            report.write_text(xml)
            return ProcessResult(argv, 2 if self.mode == "unexpected exit" else 1, 0, "", "")
        self.execution.run.side_effect = together

    def test_mixed_check_routes_known_unit_failure_without_green_or_reuse(self):
        self.mixed_build()
        self.flow.implement("GREEN_VERIFICATION")
        data = self.flow.data
        self.assertEqual(data["stage"], "IMPLEMENTATION")
        self.assertEqual(data["corrections"], 1)
        self.assertEqual(data["green_correction"]["gate"], "UNITTEST")
        self.assertIn("test_sum", data["correction_reason"])
        self.assertNotIn("MISSING_EVIDENCE", data["correction_reason"])
        self.assertFalse(data["gates"][-1]["passed"])
        self.assertEqual(data["gates"][-1]["integration_status"], "UNIT_TEST_FAILURE")
        self.assertIn("UNITTEST/unit", data["gates"][-1]["reason"])
        self.assertNotIn("verified_candidate", data)
        self.assertFalse(any(any(item["gate"] == "UNITTEST" for item in cp["records"])
                             for cp in data.get("quality_checkpoints", {}).values()))
        self.mode = "clean"
        with patch(__name__ + ".FIXED", "value = 2\n"):
            data["edits"][SOURCE] = FIXED
            data["stage"] = "GREEN_VERIFICATION"
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(data["stage"], "FINAL_REVIEW")
        self.assertEqual(data["gates"][-1]["integration_status"], "VERIFIED")
        self.assertTrue(data["gates"][-1]["negative_red"]["accepted"])
        self.assertNotIn("final", data["approvals"])

    def test_ambiguous_or_incomplete_mixed_check_cannot_trigger_a_correction(self):
        self.mixed_build()
        for self.mode in ("other", "wrong type", "skipped", "conflict", "it also failed", "missing", "unexpected exit"):
            with self.subTest(mode=self.mode), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                self.flow.implement("GREEN_VERIFICATION")
            self.assertEqual(self.flow.data["corrections"], 0)
            self.assertNotIn("verified_candidate", self.flow.data)

    def test_identical_red_case_in_an_integration_report_is_not_a_unit_correction(self):
        self.mixed_build(red_is_integration=True)
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 1)
        self.assertEqual(self.flow.data["gates"][-1]["integration_status"], "INTEGRATION_TEST_FAILURE")
        self.assertNotIn("verified_candidate", self.flow.data)

    def test_failed_precheck_does_not_diagnose_integration_before_the_build_runs(self):
        self.mixed_build()
        self.automatic_regression()
        with patch.object(self.flow, "extra_allowed", lambda _: False), self.assertRaisesRegex(Blocked, FOCUSED):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 0)
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 1)
        self.assertEqual(self.flow.data["stage"], "IMPLEMENTATION")
        self.assertNotIn("verified_candidate", self.flow.data)
        self.assertNotIn("UNITTEST", [label for label, _ in self.calls])

    def three_regressions(self):
        self.automatic_regression()
        original, = self.flow.data["red_tests"]
        self.flow.data["red_tests"] = [original, dict(original, name="test_product"),
                                      dict(original, name="test_difference")]
        run = self.execution.run.side_effect
        self.passing = ["test_product", "test_difference"]

        def partial(argv, cwd, *, label, **options):
            result = run(argv, cwd, label=label, **options)
            if label == FOCUSED:
                report = cwd / "build/red.xml"
                extra = "".join(f'<testcase classname="Calc" name="{test}"/>' for test in self.passing)
                xml = report.read_text().replace('tests="2"', f'tests="{2 + len(self.passing)}"')
                report.write_text(xml.replace("</testsuite>", extra + "</testsuite>"))
            return result
        self.execution.run.side_effect = partial

    def test_two_fixed_regressions_and_one_still_failing_allow_one_correction(self):
        self.three_regressions()
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "IMPLEMENTATION")
        self.assertEqual(self.flow.data["corrections"], 1)
        self.assertEqual(self.flow.data["gates"][-1]["red_passed"], 2)
        self.assertFalse(self.flow.data["gates"][-1]["passed"])
        self.assertFalse(self.flow.data.get("verified_candidate"))
        self.assertNotIn("test_product", self.flow.data["correction_reason"])
        self.assertIn("test_sum", self.flow.data["correction_reason"])
        self.assertNotIn("UNITTEST", [label for label, _ in self.calls])

    def test_missing_duplicated_or_contradictory_tests_are_not_progress(self):
        self.three_regressions()
        for passing in (["test_product"], ["test_product", "test_other"],
                        ["test_product", "test_product", "test_difference"],
                        ["test_product", "test_difference", "test_sum"]):
            self.passing = passing
            with self.subTest(passing=passing), self.assertRaisesRegex(Blocked, "TARGETED-GREEN"):
                self.flow.implement("GREEN_VERIFICATION")
            self.assertEqual(self.flow.data["corrections"], 0)

    def test_same_name_in_another_class_does_not_authorize_a_correction(self):
        self.automatic_regression(other_class=True)
        with self.assertRaisesRegex(Blocked, "TARGETED-GREEN"):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["corrections"], 0)

    def test_auto_respects_review_budget_permission_and_scope(self):
        self.automatic_regression()
        for change in (patch.object(self.flow, "call_limit", 1),
                       patch.object(self.flow, "extra_allowed", lambda _: False),
                       patch.object(self.flow, "auto", False),
                       patch.dict(self.flow.task, test_updates=[{"path": TEST}])):
            with change, self.assertRaisesRegex(Blocked, "TARGETED-GREEN"):
                self.flow.implement("GREEN_VERIFICATION")
            self.assertEqual(self.flow.data["corrections"], 0)

    def test_focused_correction_obeys_global_continuation_limit_and_interruption(self):
        self.automatic_regression()
        for change in ({"auto_continuations": {"first": "retry", "second": "retry", "third": "retry"}},
                       {"runs": [{"unfinished": True, "artifact_directory": "old-call"}]}):
            with self.subTest(change=change), patch.dict(self.flow.data, change):
                with self.assertRaisesRegex(Blocked, "TARGETED-GREEN"):
                    self.flow.implement("GREEN_VERIFICATION")
                self.assertEqual(self.flow.data["corrections"], 0)

    def test_auto_allows_first_focused_correction_above_low_risk_when_budgeted(self):
        self.flow.data["refinement"]["risk"] = "security"
        self.approve()
        self.automatic_regression()
        self.flow.call_limit = 10
        self.flow.extra_allowed = lambda calls: calls <= 2
        self.flow.data["model_calls"] = {"planned": {"final-review": 2}, "started": {}, "extra": 0}
        with patch.object(self.flow, "security_review", return_value=True):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual((self.flow.data["stage"], self.flow.data["corrections"]), ("IMPLEMENTATION", 1))
        self.assertIn("test_sum", self.flow.data["correction_reason"])

    def test_auto_error_and_inconsistent_exit_still_stop(self):
        self.automatic_regression()
        self.execution.run.side_effect = self.report
        for outcome in ("failure", "error"):
            self.outcome = outcome
            with self.assertRaisesRegex(Blocked, "TARGETED-GREEN"):
                self.flow.implement("GREEN_VERIFICATION")
            self.assertEqual(self.flow.data["corrections"], 0)

    def test_quick_check_next_command_drops_auto_only_for_a_test_failure(self):
        from verrun import views

        self.automatic_regression()
        self.flow.data["corrections"] = 1
        self.flow.auto_flags = lambda: ["--auto"]
        failure = dict(gate=FOCUSED, failures=1, errors=0, red_passed=0, evidence="evidence",
                       targeted_evidence="targeted-green")
        for environment in (False, True):
            with self.subTest(environment=environment), self.assertRaises(Blocked) as stopped:
                self.flow.handle_focused_failure([], dict(failure, environment_failure=environment))
            note = str(stopped.exception)
            self.flow.data.update(stage="BLOCKED", resume_stage="GREEN_VERIFICATION",
                                  events=[{"to": "BLOCKED", "from": "GREEN_VERIFICATION", "note": note}])
            shown = views.following(self.flow, None)
            self.assertEqual("resume F001 --auto" in note, environment)
            self.assertEqual(shown["commands"], [views.command(self.flow, "resume", live=environment)])
            if not environment:
                self.assertIn("without --auto", shown["text"])
        self.assertEqual(self.flow.providers.mock_calls, [])

    def test_parsed_failure_stops_for_owner_before_full_green_or_model_retry(self):
        self.outcome = "failure"
        with patch.object(self.flow, "prepare"), \
                self.assertRaisesRegex(Blocked, r"TARGETED-GREEN.*resume F001.*targeted-green"):
            self.flow.advance(stop="FINAL_REVIEW")
        self.assertEqual([label for label, _ in self.calls], ["DIFF-1", "DIFF-2", FOCUSED])
        record = self.flow.data["gates"][-1]
        self.assertEqual((record["gate"], record["tests"], record["failures"], record["exit_code"]),
                         (FOCUSED, 2, 1, 0))
        self.assertNotIn("environment_failure", record)
        self.assertEqual(json.loads(self.flow.state.file.read_text())["gates"][-1], record)
        self.assertFalse(record["passed"])
        self.assertFalse(self.flow.data.get("verified_candidate"))
        self.assertEqual(self.flow.data["corrections"], 0)
        self.assertEqual(self.flow.providers.mock_calls, [])
        evidence = self.flow.state.directory / record["evidence"]
        self.assertTrue((evidence / "targeted-green/reports/red.xml").is_file())
        self.assertFalse((evidence / "baseline-inventory").exists())
        self.assertFalse((evidence / "negative-red").exists())

    def test_parsed_test_errors_also_stop_early(self):
        self.outcome = "error"
        records = self.flow.quality_run("green")
        self.assertEqual((records[-1]["gate"], records[-1]["failures"], records[-1]["errors"]), (FOCUSED, 0, 1))
        self.assertNotIn("environment_failure", records[-1])
        self.assertNotIn("UNITTEST", [label for label, _ in self.calls])

    def test_build_environment_failure_with_no_selected_tests_stops_without_a_model_retry(self):
        quality = self.flow.cfg["quality"]
        rule = quality["red"]
        evidence_paths = set()
        for outcome, changes, log, output in (
            ("maven unavailable", {"argv": ["mvn", "test", "-Dtest", "{test_file}"], "uses": ["maven"]},
             FOCUSED, MAVEN_UNAVAILABLE),
            ("dotnet unavailable", {"argv": ["dotnet", "test", "{test_file}"]}, FOCUSED, "error NU1301"),
            ("prepare unavailable", {}, "PREPARE", "dependency cache unavailable"),
        ):
            with self.subTest(outcome=outcome):
                self.outcome = outcome
                self.calls.clear()
                with patch.dict(rule, changes), patch.dict(quality, {"prepare": [
                    {"name": "PREPARE", "argv": ["install"]}] if log == "PREPARE" else []}):
                    self.quality.permit = replace(self.permit, setup_digest=setup_digest(self.flow.cfg))
                    self.approve()
                    with patch.object(self.flow, "prepare"), self.assertRaisesRegex(
                            Blocked, r"Build environment.*resume F001.*targeted-green") as blocked:
                        self.flow.advance(stop="FINAL_REVIEW")
                expected = ["DIFF-1", "DIFF-2"]
                if outcome == "maven unavailable":
                    expected.append("mvn-version")
                self.assertEqual([label for label, _ in self.calls], [*expected, log])
                record = self.flow.data["gates"][-1]
                self.assertTrue(record["environment_failure"])
                self.assertEqual(record["tests"], 0)
                self.assertFalse(record["passed"])
                self.assertEqual(json.loads(self.flow.state.file.read_text())["gates"][-1], record)
                folder = "targeted-green/prepare" if log == "PREPARE" else "targeted-green"
                self.assertEqual(record["targeted_evidence"], folder)
                self.assertIn(self.flow.shown(record["evidence"] + "/" + folder), str(blocked.exception))
                self.assertNotIn(record["evidence"], evidence_paths)
                evidence_paths.add(record["evidence"])
                evidence = self.flow.state.directory / record["evidence"] / folder
                self.assertIn(output, (evidence / f"{log}.stderr.log").read_text())
                self.assertFalse((evidence / "reports").exists())
                self.assertEqual(self.flow.data["stage"], "GREEN_VERIFICATION")
                self.assertEqual(self.flow.data["corrections"], 0)
                self.assertEqual(self.flow.providers.mock_calls, [])

    def test_executor_refusal_is_propagated(self):
        self.outcome = "refused"
        with self.assertRaisesRegex(Blocked, "executor refused focused check"):
            self.flow.quality_run("green")
        self.assertEqual([label for label, _ in self.calls], ["DIFF-1", "DIFF-2", FOCUSED])

    def test_focused_java_probe_requires_build_permission(self):
        quality = self.flow.cfg["quality"]
        with patch.dict(quality["red"], java=21), patch("verrun.targeted_green.java_runtimes") as probe:
            self.quality.permit = replace(self.permit, setup_digest=setup_digest(self.flow.cfg),
                                          allowed_operations=OPERATIONS - {"probe"})
            with self.assertRaisesRegex(Blocked, "does not cover probe"):
                failure(self.quality, self.flow.task, self.flow.root, self.flow.state.directory / "java-evidence")
        probe.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_success_and_indeterminate_outcomes_keep_full_inventory_and_negative_red(self):
        for index, outcome in enumerate(("passed", "compiler", "timeout", "invalid", "empty")):
            with self.subTest(outcome=outcome):
                self.outcome = outcome
                self.flow.data["quality_checkpoints"] = {}
                self.calls.clear()
                record = self.flow.quality_run("green")[-1]
                self.assertTrue(record["passed"])
                self.assertEqual(self.calls[:3], [("DIFF-1", "candidate"), ("DIFF-2", "candidate"),
                                                  (FOCUSED, "targeted")])
                expected = [("UNITTEST", "candidate"), ("TEST-RED", "negative")]
                if index == 0:
                    expected.append(("UNITTEST", "inventory-baseline"))
                self.assertCountEqual(self.calls[3:], expected)
                self.assertEqual(record["baseline_inventory"]["reduced"], [])
                self.assertEqual(record["negative_red"]["accepted"], 1)
                self.assertEqual(set(self.quality.inventories), {"UNITTEST-tests"})

    def test_invalid_diff_stops_before_focused_execution(self):
        self.outcome = "bad diff"
        self.flow.quality_run("green")
        self.assertEqual([label for label, _ in self.calls], ["DIFF-1", "DIFF-2"])

    def test_selector_must_identify_one_file_and_be_used_in_the_command(self):
        task, rule = self.flow.task, self.flow.cfg["quality"]["red"]
        self.assertEqual(selected_file(task, rule), TEST)
        self.assertIsNone(selected_file(dict(task, test_files=[TEST, "other/test_calc.py"]), rule))
        self.assertIsNone(selected_file(task, dict(rule, argv=["go", "test", "./..."])))

    def test_legacy_caller_without_permit_keeps_full_green_and_negative_red(self):
        self.quality.permit = None
        record = self.flow.quality_run("green")[-1]
        self.assertTrue(record["passed"])
        self.assertEqual(record["negative_red"]["accepted"], 1)
        self.assertNotIn(FOCUSED, [label for label, _ in self.calls])

    def test_permit_without_red_cannot_start_the_focused_command(self):
        self.quality.permit = replace(self.permit, allowed_operations=OPERATIONS - {"red"})
        with self.assertRaisesRegex(Blocked, "does not cover red"):
            self.flow.quality_run("green")
        self.assertNotIn(FOCUSED, [label for label, _ in self.calls])


if __name__ == "__main__":
    unittest.main()
