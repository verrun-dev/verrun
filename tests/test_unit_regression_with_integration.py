"""A known unit regression can end a combined build before the integration tests start."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_integration_test_failure import ASSERT, ERROR, IT, SKIP, UNIT, CombinedBuild, fail
from verrun.core import Blocked


BROKEN = (fail(UNIT[0]), UNIT[1])


class UnitRegressionTest(CombinedBuild):
    def test_missing_later_module_or_complete_integration(self):
        for integration, later in ((None, False), (None, True), (IT, False)):
            with self.subTest(integration=integration, later=later):
                self.prepare(unit=BROKEN, integration=integration, later=later)
                self.correction("UNIT_TEST_FAILURE")
                self.assertNotIn("baseline_inventory", self.data["gates"][-2])

    def test_exception_with_a_passing_neighbour(self):
        self.prepare(unit=(fail(UNIT[0], ERROR), UNIT[1]), integration=None)
        self.correction("UNIT_TEST_FAILURE", "duplicate key")

    def test_every_accepted_red_must_pass_in_its_group_without_a_conflicting_result(self):
        for units, tests in (((fail(UNIT[0]),), None), ((UNIT[0], fail(UNIT[1])), None),
                             ((fail(UNIT[0]),), (*IT, UNIT[1])),
                             ((*BROKEN, UNIT[1]), None), (BROKEN, (*IT, UNIT[0])),
                             ((fail(UNIT[0], ERROR), fail(UNIT[1], ERROR)), None)):
            with self.subTest(units=units, tests=tests):
                self.prepare(unit=units, integration=tests)
                self.stopped()

    def test_unknown_skipped_incomplete_or_mixed_failures_still_stop(self):
        many = tuple(("Other", "Other", f"case{i}", "") for i in range(11))
        for inputs in (dict(unit=(*UNIT, ("Other", "Other", "unknown", ASSERT)), integration=None),
                       dict(unit=(*BROKEN, ("Other", "Other", "skipped", SKIP)), integration=None),
                       dict(unit=BROKEN, integration=(IT[0], fail(IT[1], SKIP))),
                       dict(unit=BROKEN, integration=(IT[0], fail(IT[1]))),
                       dict(unit=BROKEN, integration=None, code=2),
                       dict(unit=(*UNIT, *map(fail, many)), original=(*UNIT, *many), integration=None)):
            with self.subTest(inputs=inputs):
                self.prepare(**inputs)
                self.stopped()

    def test_failing_original_and_unavailable_environment_never_spend_a_correction(self):
        self.prepare(unit=BROKEN, integration=None, original=BROKEN)
        self.stopped("baseline checks did not pass")
        self.prepare(unit=BROKEN, integration=None, message="Cannot connect to the Docker daemon")
        self.stopped("ENVIRONMENT_FAILURE")

    def test_repair_must_verify_the_full_candidate(self):
        self.prepare(unit=BROKEN, integration=None)
        self.correction("UNIT_TEST_FAILURE")
        self.retry(fixed=True)
        self.assertEqual(self.candidates, 2)
        self.assertEqual(self.data["stage"], "FINAL_REVIEW")
        self.assertTrue(self.data["gates"][-1]["negative_red"]["accepted"])
        self.assertEqual(self.data["gates"][-1]["integration_status"], "VERIFIED")
        self.assertEqual(self.data["verified_candidate"], self.flow.candidate_hash())

    def test_persistent_regression_stops_at_the_same_limit(self):
        self.prepare(unit=BROKEN, integration=None)
        self.correction("UNIT_TEST_FAILURE")
        for _ in range(self.flow.cfg["verrun"]["max_correction_iterations"] - 1):
            self.retry(fixed=False)
        with self.assertRaisesRegex(Blocked, "Correction limit reached"):
            self.retry(fixed=False)
        self.unverified()
