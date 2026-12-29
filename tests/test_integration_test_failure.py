"""A combined check can justify an implementation correction, never an approval."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import test_targeted_green as rig
from verrun.build_execution import setup_digest
from verrun.core import Blocked
from verrun.providers import ProcessResult


ASSERT = '<failure type="AssertionError" message="wrong amount"/>'
ERROR = '<error type="DuplicateKeyException" message="duplicate key"/>'
SKIP = "<skipped/>"
UNIT = (("test_calc", "Calc", "test_existing", ""), ("test_calc", "Calc", "test_sum", ""))
IT = (("IT", "IT", "ok", ""), ("IT", "IT", "refund", ""))


def fail(case, issue=ASSERT):
    return (*case[:3], issue)


def xml(cases):
    suites = []
    for suite, owner, name, problem in cases:
        suites.append(f'<testsuite name="{suite}" tests="1" failures="{int("<failure" in problem)}" '
                      f'errors="{int("<error" in problem)}" skipped="{int("<skipped" in problem)}">'
                      f'<testcase classname="{owner}" name="{name}">{problem}</testcase></testsuite>')
    return "<testsuites>" + "".join(suites) + "</testsuites>"


class CombinedBuild(unittest.TestCase):
    def prepare(self, *, unit=UNIT, integration=IT, baseline=IT, original=UNIT,
                code=1, message="", later=False):
        self.doCleanups()
        case = rig.TargetedGreenTest("setUp")
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.flow = case.flow
        self.data = self.flow.data
        options = self.flow.cfg["quality"]
        options["integration_reports"] = ["build/integration.xml"]
        reports = options["checks"][0]["reports"] = {"unit": "build/red.xml", "it": "build/integration.xml"}
        if later:
            reports["later"] = "build/later.xml"
        case.quality.permit = replace(case.permit, setup_digest=setup_digest(self.flow.cfg))
        self.data["policy_hash"] = self.flow.policy_hash()
        case.approve()
        self.corrected = False
        self.candidates = 0

        def build(argv, cwd, *, label, **kwargs):
            if not label.startswith("UNITTEST"):
                return case.report(argv, cwd, label=label, **kwargs)
            if cwd.name == "candidate":
                self.candidates += 1
            if cwd.name == "candidate" and not self.corrected:
                units, its, status, text = unit, integration, code, message
            else:
                units, its, text = original, baseline, ""
                status = int(any(item[-1] for item in (*units, *its)))
            folder = cwd / "build"
            folder.mkdir(exist_ok=True)
            (folder / "red.xml").write_text(xml(units))
            if its is not None:
                (folder / "integration.xml").write_text(xml(its))
            if later and cwd.name != "candidate":
                (folder / "later.xml").write_text(xml((("Later", "Later", "ok", ""),)))
            return ProcessResult(argv, status, 0, "", text)
        case.execution.run.side_effect = build

    def verify(self):
        with patch.object(rig, "FIXED", self.data["edits"][rig.SOURCE]):
            self.flow.implement("GREEN_VERIFICATION")

    def unverified(self):
        self.assertNotIn("verified_candidate", self.data)
        self.assertFalse(any(row["gate"] == "UNITTEST" for cp in self.data.get("quality_checkpoints", {}).values()
                             for row in cp["records"]))

    def correction(self, status, detail="wrong amount"):
        self.verify()
        self.assertEqual(self.data["corrections"], 1)
        self.assertEqual(self.data["stage"], "IMPLEMENTATION")
        self.assertIn(detail, self.data["correction_reason"])
        self.assertEqual(self.data["gates"][-1]["integration_status"], status)
        self.assertFalse(self.data["gates"][-1]["passed"])
        self.unverified()

    def stopped(self, reason="MISSING_EVIDENCE"):
        with self.assertRaisesRegex(Blocked, reason):
            self.verify()
        self.assertEqual(self.data["corrections"], 0)
        self.unverified()

    def retry(self, *, fixed):
        self.corrected = fixed
        self.data["edits"][rig.SOURCE] = f"value = {self.candidates + 1}\n"
        self.data["stage"] = "GREEN_VERIFICATION"
        self.verify()


class IntegrationFailureTest(CombinedBuild):
    def test_a_correction_needs_another_full_build_and_negative_red(self):
        self.prepare(integration=(IT[0], fail(IT[1])))
        self.correction("INTEGRATION_TEST_FAILURE")
        self.retry(fixed=True)
        self.assertEqual(self.candidates, 2)
        self.assertEqual(self.data["stage"], "FINAL_REVIEW")
        self.assertEqual(self.data["verified_candidate"], self.flow.candidate_hash())
        self.assertEqual(self.data["gates"][-1]["integration_status"], "VERIFIED")
        self.assertTrue(self.data["gates"][-1]["negative_red"]["accepted"])

    def test_the_existing_correction_limit_applies(self):
        self.prepare(integration=(IT[0], fail(IT[1])))
        self.correction("INTEGRATION_TEST_FAILURE")
        limit = self.flow.cfg["verrun"]["max_correction_iterations"]
        for _ in range(limit - 1):
            self.retry(fixed=False)
        with self.assertRaisesRegex(Blocked, "Correction limit reached"):
            self.retry(fixed=False)
        self.unverified()

    def test_assertions_or_a_local_exception_with_a_passing_neighbour(self):
        for tests, detail in (((fail(IT[0]), fail(IT[1])), "wrong amount"),
                              ((IT[0], fail(IT[1], ERROR)), "duplicate key"),
                              ((*IT, ("test_calc", "Calc", "test_new", ASSERT)), "wrong amount")):
            with self.subTest(tests=tests):
                self.prepare(integration=tests)
                self.correction("INTEGRATION_TEST_FAILURE", detail)

    def test_missing_ambiguous_or_incomplete_results_still_stop(self):
        broken = (IT[0], fail(IT[1]))
        many = tuple(("IT", "IT", f"case{i}", "") for i in range(11))
        for inputs in (dict(integration=None), dict(integration=None, code=0),
                       dict(integration=(fail(IT[0], ERROR), fail(IT[1], ERROR))),
                       dict(integration=(*IT, ("Other", "Other", "unknown", ASSERT))),
                       dict(integration=(fail(IT[0], SKIP), fail(IT[1]))),
                       dict(integration=broken, code=2),
                       dict(integration=broken, unit=(fail(UNIT[0]), UNIT[1])),
                       dict(integration=tuple(map(fail, many)), baseline=many)):
            with self.subTest(inputs=inputs):
                self.prepare(**inputs)
                self.stopped()

    def test_environment_failure_and_a_failing_original_are_not_corrected(self):
        broken = (IT[0], fail(IT[1], ERROR))
        self.prepare(integration=broken, message="Could not find a valid Docker environment")
        self.stopped("ENVIRONMENT_FAILURE")
        self.prepare(integration=broken, baseline=broken)
        self.stopped("baseline checks did not pass")
