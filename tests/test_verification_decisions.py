"""Checkpoint reuse, live review and the negative RED control have distinct requirements."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.kernel import Blocked, sha
from verrun.verification.run_decisions import compile_sources
from verrun.verification.run_evidence import require_baseline
from verrun.verification_coverage import Coverage
from verrun.verification.run_decisions import keep_for_review, may_replay, needs_negative_red


class VerificationDecisionsTest(unittest.TestCase):
    def setUp(self):
        self.passing = [{"gate": "TEST", "passed": True, "tests": 3}]
        self.checkpoint = {"policy_hash": "current", "records": self.passing}
        self.runtime = [{"python3": ["/bin/python3", 123]}, {}]

    def test_compiler_may_only_name_current_changes_in_the_approved_single_build(self):
        edits = {"changed": "new", "same": "old", "new": "created", "gone": None, "other": "new"}
        manifest = {key: {"sha256": sha(b"old")} for key in ("changed", "same", "gone")}

        def sources(green=True, coverage=Coverage(), checks=1):
            return compile_sources(["changed", "same", "new", "gone"], edits, manifest,
                                   green=green, integration=coverage, check_count=checks)

        self.assertEqual(sources(), {"changed", "new"})
        self.assertFalse(sources(green=False))
        self.assertFalse(sources(checks=2))
        self.assertFalse(sources(coverage=None))
        self.assertFalse(sources(coverage=Coverage(skip_override=["it"])))

    def test_only_a_complete_baseline_can_justify_a_correction_or_comparison(self):
        inventory = {"TEST": {"method": 1}}
        require_baseline(self.passing, inventory, integration=True)
        with self.assertRaisesRegex(Blocked, "No baseline"):
            require_baseline(self.passing, {}, integration=True)
        for key in ("errors", "skipped", "failures", "environment_failure"):
            with self.subTest(key=key), self.assertRaises(Blocked) as caught:
                require_baseline([dict(self.passing[0], **{key: 1})], inventory, integration=True)
            if key == "environment_failure":
                self.assertEqual(caught.exception.code, key)

    def test_replay_requires_a_current_policy_and_reusable_records(self):
        for checkpoint, policy in ((None, "current"), (self.checkpoint, "old"),
                                   ({"policy_hash": "", "records": self.passing}, ""),
                                   ({"policy_hash": "current", "records": []}, "current")):
            with self.subTest(checkpoint=checkpoint, policy=policy):
                self.assertFalse(may_replay(checkpoint, "green", policy, engine=True, runtime=self.runtime))

    def test_only_engine_green_replay_requires_runtime_identity(self):
        self.assertTrue(may_replay(self.checkpoint, "green", "current", engine=True, runtime=self.runtime))
        self.assertFalse(may_replay(self.checkpoint, "green", "current", engine=True, runtime=[{}, {}]))
        self.assertTrue(may_replay(self.checkpoint, "green", "current", engine=False, runtime=None))
        self.assertTrue(may_replay(self.checkpoint, "red", "current", engine=True, runtime=None))
        self.assertTrue(keep_for_review(self.passing, "green", engine=False))

    def test_optional_tool_absence_is_for_live_engine_review_only(self):
        for unavailable in ({"missing": "lint"}, {"reason": "tool unavailable"}):
            with self.subTest(unavailable=unavailable):
                records = [*self.passing, {"gate": "LINT", "passed": True, **unavailable}]
                checkpoint = {**self.checkpoint, "records": records}
                self.assertTrue(keep_for_review(records, "green", engine=True))
                self.assertFalse(keep_for_review(records, "red", engine=True))
                self.assertFalse(keep_for_review(records, "green", engine=False))
                self.assertFalse(may_replay(checkpoint, "green", "current", engine=True, runtime=self.runtime))

    def test_preview_keeps_reported_failures_but_no_missing_report(self):
        for result, expected in (({"outcome": "failed"}, True), ({"outcome": "skipped"}, False),
                                 ({"outcome": "passed", "no_report": True}, False)):
            with self.subTest(result=result):
                checkpoint = {**self.checkpoint, "records": [result]}
                self.assertEqual(keep_for_review([result], "preview", engine=True), expected)
                self.assertEqual(may_replay(checkpoint, "preview", "current", engine=True, runtime=None), expected)

    def test_negative_red_requires_all_checks_to_pass(self):
        accepted = ["RateTest.test_discount"]
        self.assertTrue(needs_negative_red("green", accepted, self.passing, engine=True))
        failed = [*self.passing, {"gate": "BUILD", "passed": False}]
        self.assertFalse(needs_negative_red("green", accepted, failed, engine=True))
        self.assertFalse(keep_for_review(failed, "green", engine=True))
        self.assertFalse(may_replay({**self.checkpoint, "records": failed}, "green", "current",
                                    engine=True, runtime=self.runtime))

    def test_empty_build_cannot_supply_evidence_for_a_required_control(self):
        self.assertFalse(keep_for_review([], "green", engine=True))
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            needs_negative_red("green", ["RateTest.test_discount"], [], engine=True)

    def test_no_negative_red_without_accepted_tests_or_outside_engine_green(self):
        for stage, engine, accepted in (("green", True, []), ("green", True, None), ("green", False, ["test"]),
                                        ("red", True, ["test"]), ("preview", True, ["test"])):
            with self.subTest(stage=stage, engine=engine, accepted=accepted):
                self.assertFalse(needs_negative_red(stage, accepted, [], engine=engine))
                self.assertFalse(needs_negative_red(stage, accepted, self.passing, engine=engine))


if __name__ == "__main__":
    unittest.main()
