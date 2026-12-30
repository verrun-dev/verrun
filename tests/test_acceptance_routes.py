"""An execution promise must be achievable before the task goes to its writers."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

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
                     "Run the scratch\nprobe", "Run a manual CLI test and document the result"):
            with self.subTest(text), self.assertRaises(Blocked):
                self.check("AC2 [check: CONSUMERS] " + text)

    def test_source_review_negation_and_descriptions_are_not_execution_requirements(self):
        for text in ("Source inspection confirms the declarations.", "Do not run javap.",
                     "No scratch probes are needed.", "Document the manual CLI workflow.",
                     "The README describes how to run javap.", "A public method appears in the source.",
                     "Run the regular test suite.", "Existing tests cover the CLI output.",
                     "Use source inspection instead of temporary probes."):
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
