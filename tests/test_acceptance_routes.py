"""An execution promise must be achievable before the task goes to its writers."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_auto_run import AutoRun, NEW
from verrun import main
from verrun.contract import acceptance
from verrun.kernel import Blocked
import test_verrun as fixture


READY = dict(outcome="ready", implementation_files=[fixture.PROD_PATH], test_files=[fixture.TEST_PATH])
ABI = "9. **AC9** Compare the legacy ABI. Verification may use temporary artifacts outside the tracked diff."


class AcceptanceRoutes(unittest.TestCase):
    def check(self, text, *, cfg=fixture.CFG, **details):
        spec = f"## Acceptance criteria (required)\n{text}\n## Out of scope\nRun ad hoc probes."
        acceptance.check_refinement(cfg, {**READY, **details}, spec)

    def test_a_problem_names_the_criterion_and_checks_without_repeating_commands(self):
        with self.assertRaises(Blocked) as error:
            self.check(ABI)
        self.assertEqual(error.exception.code, "refinement_scope")
        self.assertIn("AC9", str(error.exception))
        self.assertIn("MAVEN-JAVA-21, CONSUMERS, MAVEN-JAVA-11", str(error.exception))
        self.assertNotIn("legacy ABI", str(error.exception))

    def test_unavailable_executions_cannot_be_hidden_by_a_real_but_unrelated_check(self):
        for text in ("Compare `javap -s Foo` signatures", "Compile LegacyProbe.kt in scratch space",
                     "Use a scratch probe", "Run an ad hoc Java caller", "Manual CLI smoke test",
                     "Manually run `app --foo`", "Use temporary probes", "Run the CLI manually",
                     "Document the API. Also run javap", "Run javap with no arguments",
                     "Run the scratch\nprobe", "Run a manual CLI test and document the result",
                     "Source inspection and a javap comparison are both required",
                     "Verify the docs and run a manual CLI check", "Execute `javap` by hand",
                     "A manual run of the CLI must succeed", "Compile scratch `Compat.kt` as a probe"):
            with self.subTest(text), self.assertRaises(Blocked):
                self.check("AC2 [check: CONSUMERS] " + text)

    def test_source_review_negation_and_descriptions_are_not_execution_requirements(self):
        for text in ("Source inspection confirms the declarations.", "Do not run javap.",
                     "No scratch probes are needed.", "Document the manual CLI workflow.",
                     "The README describes how to run javap.", "A public method appears in the source.",
                     "Run the regular test suite.", "Existing tests cover the CLI output.",
                     "Use source inspection instead of temporary probes.",
                     "The README shows a manual CLI example.", "Inspect src/AppProbe.kt for consistency.",
                     "Change the docs for the manual CLI run.", "No javap comparison is required.",
                     "Inspect the source of HealthProbe.", "Source inspection of javap support."):
            with self.subTest(text):
                self.check(text)
        self.check(ABI, outcome="needs_clarification")

    def test_only_exact_applicable_check_names_and_surviving_test_paths_are_routes(self):
        self.check("[check: MAVEN-JAVA-21] runs the regression.")
        self.check("[check: CONSUMERS] exercises existing callers.")
        self.check(f"[test: {fixture.TEST_PATH}] invokes javap automatically.")
        for text, detail in (("[check: MAVEN-JAVA-2]", {}), ("[check: consumers]", {}),
                             ("[check: CONSUMERS]", dict(implementation_files=["README.md"])),
                             ("[test: T.kt]", {}), (f"[test: {fixture.TEST_PATH}]", dict(delete_files=[fixture.TEST_PATH]))):
            with self.subTest(text), self.assertRaises(Blocked):
                self.check(text, **detail)

    def test_a_real_javap_check_or_an_approved_probe_class_can_supply_evidence(self):
        cfg = {"file_rules": fixture.CFG["file_rules"],
               "quality": {"checks": [dict(name="ABI", argv=["/jdk/bin/javap", "com.example.Client"])]}}
        self.check("[check: ABI] compares javap descriptors.", cfg=cfg)
        self.check("Run LinkedProbe.kt", test_files=["shop-dsl/src/test/kotlin/LinkedProbe.kt"])


class AcceptanceRetry(AutoRun):
    def refusals(self, stage, *failures):
        self.providers.detail.update(risk="normal", pipeline="standard")
        invoke = self.providers.invoke
        answers = iter(failures)

        def answer(role, model, prompt, cwd, schema):
            result = invoke(role, model, prompt, cwd, schema)
            if result.data["stage"] == stage:
                bad = next(answers, None)
                if stage == "refine" and bad:
                    heading = "## Acceptance criteria"
                    self.assertIn(heading, result.data["report"])
                    result.data["report"] = result.data["report"].replace(heading, heading + "\n" + bad)
                if stage == "plan":
                    result.data["plan_files"] = [{"path": fixture.PROD_PATH, "change": "modify"},
                                                 {"path": fixture.TEST_PATH, "change": "add_tests"}]
                    result.data["report"] = bad or f"AC9 Test the unchanged result in [test: {fixture.TEST_PATH}]."
            return result

        self.providers.invoke = answer

    def test_refinement_repair_is_before_approval_and_preserves_reviews(self):
        self.refusals("refine", ABI)
        code, output = self.auto(*NEW, "--max-calls", "8")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages()[:5], ["refine", "refine", "plan", "review", "review"])
        first, retry = self.providers.inputs[:2]
        self.assertIn("CONSUMERS (production only)", first)
        self.assertIn("AC9 requires a manual or scratch execution", retry)
        self.assertNotIn(ABI, self.flow().spec_path.read_text())

    def test_no_retry_beyond_budget_or_approval_of_impossible_proof(self):
        self.refusals("refine", ABI)
        code, output = self.auto(*NEW, "--max-calls", "1")
        self.assertEqual(code, main.STOPPED, output)
        self.assertEqual(self.stages(), ["refine"])
        self.assertEqual(self.state()["approvals"], {})

    def test_plan_is_checked_even_with_valid_declarations_before_any_review(self):
        self.refusals("plan", "AC9 Compare javap descriptors.")
        code, output = self.auto(*NEW, "--max-calls", "8")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages()[:5], ["refine", "plan", "plan", "review", "review"])
        correction = self.providers.inputs[2]
        self.assertIn("Missing evidence route", correction)
        self.assertIn("AC9 requires an unconfigured javap execution", correction)
        self.assertIn("MAVEN-JAVA-21, CONSUMERS, MAVEN-JAVA-11", correction)

    def test_plan_with_repeated_unavailable_execution_cannot_reach_review(self):
        self.refusals("plan", "AC9 Run scratch probes.", "AC9 Compile ExtraProbe.kt.")
        code, output = self.auto(*NEW, "--max-calls", "8")
        self.assertEqual(code, main.STOPPED, output)
        self.assertIn("a probe outside test_files", output)
        self.assertEqual(self.stages(), ["refine", "plan", "plan"])
        self.assertNotIn("plan", self.state()["approvals"])
