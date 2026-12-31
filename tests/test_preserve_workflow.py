"""A refactor proves the existing behaviour and every added test before changing production."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.class_evidence import MissingTestMethod
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.intake import HEADINGS, RefusedTestUpdate, validate_refinement
from verrun.main import Auto
from verrun.quality import Quality
from verrun.views import test_update_lines
from verrun.workflow import Workflow


SOURCE, TEST = "src/calc.py", "tests/test_calc.py"
OLD = "def value(): return 1\n"
NEW = "def value():\n    return 1\n"
TESTS = "def test_value():\n    assert value() == 1\n"
MORE = TESTS + "\ndef test_extra():\n    assert value() > 0\n"
SPEC = "# F001\n" + "".join(f"## {heading}\nDescription.\n" for heading in HEADINGS)


class PreserveWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for path, contents in ((SOURCE, OLD), (TEST, TESTS)):
            (self.root / path).parent.mkdir()
            (self.root / path).write_text(contents)
        self.cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        local = self.root / self.cfg["verrun"]["local_directory"]
        task = {"id": "F001", "kind": "refactor", "directory": ".verrun/local/tasks/F001"}
        quality = Quality(self.cfg, cache=local / "cache/consumers")
        self.flow = Workflow(self.root, self.cfg, task, State(local / task["id"], task), None, quality)
        fingerprint, manifest = read_manifest(self.root, [SOURCE, TEST])
        base = dict(commit="1" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.flow.data.update(baseline=base, stage="TEST_IMPLEMENTATION")
        self.configure()
        self.enterContext(patch("verrun.workflow.identity", return_value=base))
        runtime = [{"python3": [sys.executable, 1]}, {}]
        self.enterContext(patch.object(Quality, "runtime_identity", return_value=runtime))
        self.enterContext(patch.object(Quality, "process", side_effect=AssertionError("Unexpected command")))
        self.enterContext(patch.object(Quality, "red", side_effect=AssertionError("Unexpected RED")))
        self.enterContext(patch.object(Quality, "green", autospec=True, side_effect=self.green))
        self.flow.invoke = self.invoke
        self.writers, self.runs = [], []
        self.methods = {"baseline": ["test_value"], "tests": ["test_value", "test_extra"],
                        "candidate": ["test_value", "test_extra"]}
        self.outcome = {}

    def configure(self, tests=True):
        detail = dict(outcome="ready", risk="low", pipeline="fast", title="Extract helper", paths=[SOURCE, TEST],
                      test_files=[TEST] if tests else [], implementation_files=[SOURCE], verification="preserve",
                      red_suite="test_calc" if tests else None, findings=[])
        self.flow.data["refinement"] = validate_refinement(self.root, self.cfg, self.flow.task, detail, SPEC)
        self.flow.configure_scope(detail)
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        self.flow.state.save()
        return detail

    def invoke(self, stage, role, *args, **kwargs):
        self.writers.append(stage)
        path, text = {"tests": (TEST, MORE), "implement": (SOURCE, NEW)}[stage]
        return {"changes": [{"path": path, "content": text}]}

    def green(self, quality, task, workspace, evidence, before, edited, derived=None):
        stage = "candidate" if SOURCE in edited else "tests" if TEST in edited else "baseline"
        self.runs.append(stage)
        self.assertEqual((workspace / SOURCE).read_text(), NEW if stage == "candidate" else OLD)
        self.assertEqual((workspace / TEST).read_text(), edited.get(TEST, TESTS))
        tests = self.methods[stage]
        body = "".join(f'<testcase classname="Calc" name="{name}"/>' for name in tests)
        (workspace / "build").mkdir()
        (workspace / "build/tests.xml").write_text(
            f'<testsuite name="calc" tests="{len(tests)}" failures="0" errors="0">{body}</testsuite>')
        counts, _ = quality.collect(workspace, "build/tests.xml", evidence, "UNITTEST-tests")
        checks = [dict(gate=f"DIFF-{i + 1}", passed=True) for i in range(len(edited))]
        record = dict(gate="UNITTEST", passed=True, exit_code=0, reports={"tests": counts}, **counts)
        return [*checks, {**record, **self.outcome.get(stage, {})}]

    def run_stage(self):
        self.flow.implement(self.flow.data["stage"])

    def test_refactoring_without_new_tests_still_proves_the_baseline_inventory(self):
        detail = self.configure(False)
        self.methods["candidate"] = ["test_value"]
        auto = Auto("new refactor --auto")
        self.assertIsNone(auto.refusal(self.flow, "baseline", None, False))
        self.flow.data["refinement"] = {**detail, "verification": "green"}
        self.assertIn("no test file", auto.refusal(self.flow, "baseline", None, False))
        self.flow.data["refinement"] = detail
        for _ in range(3):
            self.run_stage()
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")
        self.assertEqual(self.writers, ["implement"])
        self.assertCountEqual(self.runs, ["baseline", "candidate"])
        self.assertIn("complete baseline test inventory", self.flow.quality_summary())

    def test_only_additions_run_before_implementation_and_again_in_the_full_green(self):
        self.assertEqual(self.flow.task["red_suite"], "test_calc")
        self.run_stage()
        self.assertEqual(self.writers, ["tests"])
        self.assertCountEqual(self.runs, ["baseline", "tests"])
        self.run_stage()
        self.run_stage()
        self.assertEqual(self.writers, ["tests", "implement"])
        self.assertCountEqual(self.runs, ["baseline", "tests", "candidate"])
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")
        self.assertIn("Characterisation on original production code passed", self.flow.quality_summary())
        self.assertEqual((self.root / SOURCE).read_text(), OLD)
        self.assertEqual((self.root / TEST).read_text(), TESTS)
        gate = self.flow.data["gates"][0]
        path = self.flow.state.directory / gate["evidence"] / "UNITTEST-tests/tests.xml"
        path.write_text("changed")
        with self.assertRaisesRegex(Blocked, "evidence differs"):
            self.flow.quality_summary()

    def test_a_changed_test_proposal_needs_its_own_proof_without_production_edits(self):
        self.run_stage()
        self.run_stage()
        self.flow.data["edits"][TEST] = MORE.replace("> 0", ">= 1")
        self.run_stage()
        self.assertEqual(self.runs.count("tests"), 2)
        self.assertIn("Characterisation", self.flow.quality_summary())

    def test_a_test_missing_from_the_final_run_cannot_be_replaced_by_another(self):
        self.methods["candidate"] = ["test_value", "test_other"]
        self.run_stage()
        self.run_stage()
        with self.assertRaisesRegex(Blocked, "every characterisation test"):
            self.run_stage()
        self.assertNotIn("verified_candidate", self.flow.data)

    def test_undiscovered_additions_return_to_the_test_writer(self):
        self.methods["tests"] = ["test_value"]
        self.run_stage()
        self.assertEqual(self.flow.data["stage"], "TEST_IMPLEMENTATION")
        self.assertIn("Add a characterisation test", self.flow.data["red_feedback"])
        self.assertEqual(self.writers, ["tests"])

    def test_missing_method_uses_existing_test_retry_budget_only(self):
        with patch.object(self.flow, "quality_run", side_effect=MissingTestMethod("missing PriceTest.price")):
            self.run_stage()
            self.assertEqual(self.flow.data["stage"], "TEST_IMPLEMENTATION")
            self.assertIn("PriceTest.price", self.flow.data["red_feedback"])
            self.assertEqual(self.flow.data["red_corrections"], 1)
            self.assertEqual(self.writers, ["tests"])
        with patch.object(self.flow, "quality_run", side_effect=Blocked("configuration issue")):
            with self.assertRaisesRegex(Blocked, "configuration issue"):
                self.run_stage()
        self.assertEqual(self.flow.data["red_corrections"], 1)

    def test_inventory_directory_stays_in_owner_evidence_only(self):
        folder = self.flow.state.directory / "green-evidence-ex_123"
        diagnostic = "MISSING_EVIDENCE: GREEN did not confirm the new test method Calc.test_extra."
        with self.assertRaises(MissingTestMethod) as caught:
            with self.flow._inventory_check([], folder, self.flow.candidate_hash):
                raise MissingTestMethod(diagnostic, code="missing_evidence")
        self.assertIn(self.flow.shown(folder.name), str(caught.exception))
        with patch.object(self.flow, "quality_run", side_effect=caught.exception):
            self.run_stage()
        self.assertIn(diagnostic, self.flow.data["red_feedback"])
        self.assertNotIn(folder.name, self.flow.data["red_feedback"])

    def test_green_correction_omits_directory_but_owner_stop_keeps_it(self):
        self.flow.task["verification"] = "green"
        self.flow.data.update(stage="GREEN_VERIFICATION", edits={TEST: MORE, SOURCE: NEW})
        self.flow.grant(self.flow.planned_calls())
        self.flow.auto, self.flow.call_limit = True, 10
        evidence = self.flow.shown("green-evidence-green_123")
        diagnostic = "MISSING_EVIDENCE: no new test ran from tests/test_calc.py"
        error = Blocked(f"{diagnostic}. Evidence: {evidence}", code="missing_evidence")
        with patch.object(self.flow, "quality_run", side_effect=error), \
                patch.object(self.flow, "allow_auto_continuation", return_value=True) as allow:
            self.run_stage()
        self.assertIn(evidence, allow.call_args.args[0].reason)
        self.assertIn(diagnostic, self.flow.data["correction_reason"])
        self.assertNotIn(evidence, self.flow.data["correction_reason"])

    def test_resumed_test_writer_gets_diagnostics_and_diff_without_local_evidence_paths(self):
        evidence = self.flow.shown("green-evidence-old_123")
        diagnostic = "MISSING_EVIDENCE: no new test method confirmed for Calc"
        additions = "\nYour earlier additions:\n+test_extra"
        self.flow.data.update(red_feedback=f"Correction 1 of 2. {diagnostic}. Evidence: {evidence}",
                              correction_reason=f"GREEN failed.\n\n{diagnostic}. Evidence: {evidence}.{additions}")
        with patch.object(self.flow, "invoke", side_effect=Blocked("stop here")) as invoke:
            with self.assertRaisesRegex(Blocked, "stop here"):
                self.run_stage()
        context = invoke.call_args.args[3]
        self.assertIn(f"Correction 1 of 2. {diagnostic}", context.values())
        self.assertIn(f"GREEN failed.\n\n{diagnostic}{additions}", context.values())

    def test_a_named_characterisation_suite_cannot_be_substituted(self):
        other = "tests/test_other.py"
        self.flow.task["test_files"].append(other)
        self.flow.data["edits"] = {other: MORE}
        with self.assertRaisesRegex(Blocked, "approved characterisation suite"):
            self.flow.quality_run("green", characterisation=True)
        self.assertFalse(self.runs)

    def test_failures_on_the_original_code_go_to_the_test_writer(self):
        self.outcome["tests"] = {"passed": False, "failures": 1}
        self.run_stage()
        self.assertEqual(self.flow.data["stage"], "TEST_IMPLEMENTATION")
        self.assertIn("unchanged production code", self.flow.data["red_feedback"])
        self.assertEqual(self.writers, ["tests"])

    def test_a_positive_verdict_cannot_hide_a_skip_or_error(self):
        for key in ("errors", "skipped", "failures"):
            self.outcome["tests"] = {key: 1}
            self.flow.data["edits"] = {}
            self.flow.data["quality_checkpoints"] = {}
            with self.subTest(key=key), self.assertRaisesRegex(Blocked, "no failures, errors or skipped"):
                self.run_stage()
        self.assertNotIn("implement", self.writers)

    def test_missing_inventory_and_reduced_baseline_multiplicity_both_stop(self):
        self.configure(False)
        self.methods.update(baseline=["test_value[1]", "test_value[2]"], candidate=["test_value[1]"])
        self.run_stage()
        self.run_stage()
        with self.assertRaisesRegex(Blocked, "complete baseline test inventory"):
            self.run_stage()
        with self.assertRaisesRegex(Blocked, "complete baseline test inventory"):
            self.flow.preserved_inventory([dict(passed=True, tests=1)])
        self.assertNotIn("verified_candidate", self.flow.data)

    def test_no_report_configuration_cannot_prove_preservation(self):
        self.cfg["quality"]["checks"][0].pop("reports")
        with self.assertRaisesRegex(Blocked, "baseline test inventory"):
            self.configure(False)

    def test_explicit_phases_override_the_marker_and_bind_approved_lines(self):
        before = dict(path=TEST, before="    assert value() == 1", reason="Change one expectation",
                      after="    assert value() == 2, '[F001 regression]'", phase="before_red")
        later = dict(path=TEST, before="def test_value():", reason="Check an extra property after RED",
                     after="def test_value():\n    assert value() > 0, '[F001 regression]'", phase="before_green")
        detail = {**self.configure(), "pipeline": "standard", "verification": "red", "test_updates": [before, later]}
        checked = validate_refinement(self.root, self.cfg, self.flow.task, detail, SPEC)
        self.flow.data["refinement"] = checked
        self.flow.configure_scope(checked)
        self.assertEqual(self.flow.approved_scope()["test_updates"], [before, later])
        shown = "\n".join(test_update_lines(self.root, [before, later], [before]))
        self.assertEqual(shown.count("Made before RED"), 1)
        self.assertEqual(shown.count("Made before GREEN"), 1)
        self.assertIn("phase: before_red", self.flow.test_updates_wording("tests"))
        self.assertIn("phase: before_green", self.flow.test_updates_wording("implement"))
        self.flow.data["edits"][TEST] = MORE
        self.flow.use_test_updates(before_red=True)
        red = MORE.replace(before["before"], before["after"])
        self.assertEqual(self.flow.data["edits"][TEST], red)
        self.flow.lock_red_tests()
        self.flow.use_test_updates()
        self.flow.require_red_tests()
        self.assertIn(later["after"], self.flow.data["edits"][TEST])
        final = self.flow.data["edits"][TEST]
        self.assertEqual(self.flow.negative_red_edits({TEST: final}), {TEST: red})
        for changed in (final.replace("[F001 regression]", "missing"), final + "\n# unapproved\n"):
            with self.assertRaisesRegex(Blocked, "unapproved difference"):
                self.flow.negative_red_edits({TEST: changed})
        self.flow.data["red_test_text"][TEST] = "changed"
        with self.assertRaisesRegex(Blocked, "not the test text"):
            self.flow.negative_red_edits({TEST: final})
        detail["test_updates"] = [{**before, "after": "    assert value() == 2  # [F001 regression]"}]
        with self.assertRaisesRegex(RefusedTestUpdate, "failure message"):
            validate_refinement(self.root, self.cfg, self.flow.task, detail, SPEC)
