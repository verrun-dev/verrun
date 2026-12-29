"""Checkpoint reuse, live review and the negative RED control have distinct requirements."""
from contextlib import contextmanager
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_feature_evidence as jvm
import test_green_method_proof as python
from verrun import class_evidence, feature_evidence
from verrun.kernel import Blocked, sha
from verrun.verification.run_decisions import compile_sources
from verrun.verification.run_evidence import require_baseline
from verrun.verification_coverage import Coverage
from verrun.verification.run_decisions import keep_for_review, may_replay, needs_negative_red
from verrun.verification.run_decisions import ProofRequirement, needs_new_build
from verrun.workflow_steps.quality_evidence import RecordedRuns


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


class OlderEvidenceTest(unittest.TestCase):
    """An intact checkpoint can be older than a proof the task owes. The rule knows marks, never a technology."""
    PROOFS = {"file and field": ("proof/cases.json", "case_count"), "file": ("proof/methods.json",),
              "field": ("reported_files",)}

    def decide(self, *, lost=(), owed=()):
        """The answer for a checkpoint without the lost marks, and what the task was asked on the way."""
        marks = {mark for names in self.PROOFS.values() for mark in names} - set(lost)
        files = {f"green-evidence-1/{mark}": "digest" for mark in marks if mark.startswith("proof/")}
        fields = {mark: 1 for mark in marks if not mark.startswith("proof/")}
        checkpoint = {"evidence": {"green-evidence-1/CHECK.log": "digest", **files},
                      "records": [{"gate": "FIRST"}, {"gate": "BUILD", "baseline_inventory": fields}, {"gate": "LATER"}]}
        asked = []
        proofs = [ProofRequirement(file=names[0] if kind != "field" else None,
                                   field=names[-1] if kind != "file" else None,
                                   required=lambda kind=kind: asked.append(kind) or kind in owed)
                  for kind, names in self.PROOFS.items()]
        return needs_new_build(checkpoint, proofs), asked

    def test_a_proof_without_any_mark_needs_a_build_only_when_the_task_owes_it(self):
        for kind, marks in self.PROOFS.items():
            with self.subTest(kind=kind):
                self.assertEqual(self.decide(lost=marks, owed=[kind]), (True, [kind]))
                self.assertEqual(self.decide(lost=marks), (False, [kind]))

    def test_a_proof_with_one_mark_left_is_broken_and_never_older(self):
        for lost in self.PROOFS["file and field"]:
            with self.subTest(lost=lost):
                self.assertEqual(self.decide(lost=[lost], owed=self.PROOFS), (False, []))

    def test_a_complete_checkpoint_never_asks_what_the_task_owes(self):
        self.assertEqual(self.decide(owed=self.PROOFS), (False, []))

    def test_the_task_is_asked_in_order_until_a_proof_is_missing(self):
        everything = [mark for marks in self.PROOFS.values() for mark in marks]
        self.assertEqual(self.decide(lost=everything, owed=["file", "field"]), (True, ["file and field", "file"]))

    def test_a_report_that_ends_with_the_name_of_a_proof_is_not_the_proof(self):
        checkpoint = {"evidence": {"green-evidence-1/reports/proof/cases.json": "digest"}, "records": [{}]}
        proof = ProofRequirement(file="proof/cases.json", required=lambda: True)
        self.assertTrue(needs_new_build(checkpoint, [proof]))

    def test_an_inventory_key_and_an_evidence_filename_cannot_substitute_for_each_other(self):
        checkpoint = {"evidence": {"green-evidence-1/method_files": "digest"},
                      "records": [{"baseline_inventory": {"proof/cases.json": []}}]}
        for proof in (ProofRequirement(file="proof/cases.json", required=lambda: True),
                      ProofRequirement(field="method_files", required=lambda: True)):
            self.assertTrue(needs_new_build(checkpoint, [proof]))


class OlderEvidenceInTheEngineTest(unittest.TestCase):
    """The same saved build, through the real workflow: GREEN may build it again, a review may not."""
    PROOFS = {"class": (jvm.FeatureEvidenceTest, (class_evidence.PROOF, "required_classes")),
              "method": (python.GreenMethodProofTest, (feature_evidence.PYTHON_PROOF,)),
              "file": (python.GreenMethodProofTest, ("method_files",))}

    @contextmanager
    def built(self, kind):
        """A workflow with one complete GREEN build, and the marks this kind of proof left in it."""
        fixtures, marks = self.PROOFS[kind]
        fixture = fixtures()
        with self.subTest(proof=kind):
            try:
                fixture.setUp()
                flow, path = fixture.flow, "tests/price.test.ts"
                if kind == "method":
                    fixture.extra = [(python.TEST, "test_new")]
                if kind == "file":
                    flow.cfg["quality"]["red"]["report_identity"] = "classname_path"
                    flow.task["test_files"] = [path]
                    flow.data["edits"] = {python.SOURCE: "value = 2\n", path: "test('price', () => {})\n"}
                    fixture.extra = [(path, "price")]
                flow.data["policy_hash"] = flow.policy_hash()
                yield flow, flow.quality_run("green"), marks
            finally:
                fixture.doCleanups()

    def review(self, flow):
        candidate = flow.candidate_hash()
        return RecordedRuns(flow).passed("green", candidate, candidate)[1]

    def builds(self, flow):
        return len(list(flow.state.directory.glob("green-evidence-*")))

    def age(self, flow, marks):
        """Leave the checkpoint as an engine without this proof would have saved it. Returns one of its reports."""
        checkpoint, = flow.data["quality_checkpoints"].values()
        for record in checkpoint["records"]:
            for mark in marks:
                record.get("baseline_inventory", {}).pop(mark, None)
                name = f"{record['evidence']}/{mark}"
                if checkpoint["evidence"].pop(name, None):
                    (flow.state.directory / name).unlink()
        return flow.state.directory / next(name for name in checkpoint["evidence"] if name.endswith(".xml"))

    def test_an_older_build_is_replaced_by_green_and_refused_by_a_review_of_the_same_data(self):
        for kind in self.PROOFS:
            with self.built(kind) as (flow, complete, marks):
                self.assertEqual((flow.quality_run("green"), self.review(flow)), (complete, complete))
                self.age(flow, marks)
                with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                    self.review(flow)
                self.assertEqual(self.builds(flow), 1)
                new = flow.quality_run("green")
                self.assertNotEqual(new[0]["evidence"], complete[0]["evidence"])
                self.assertEqual((flow.quality_run("green"), self.review(flow), self.builds(flow)), (new, new, 2))

    def test_a_changed_or_lost_file_stops_an_older_build_before_its_age_is_considered(self):
        for kind in self.PROOFS:
            with self.built(kind) as (flow, _, marks):
                report = self.age(flow, marks)
                for damage, stop in ((lambda: report.write_text("changed"), "evidence differs"),
                                     (report.unlink, "manifest is incomplete")):
                    damage()
                    for use in (lambda: flow.quality_run("green"), lambda: self.review(flow)):
                        with self.assertRaisesRegex(Blocked, stop):
                            use()
                self.assertEqual(self.builds(flow), 1)


if __name__ == "__main__":
    unittest.main()
