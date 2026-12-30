"""A reviewer cannot create a new owner exception by labelling prose."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.contract import acceptance
from verrun.core import Blocked
from verrun.review_tracking import ReviewRound, approval_digests
from verrun.rules import validate_findings
from verrun.workflow_steps import owner_evidence as owner


GAP = dict(kind="external_evidence_gap", severity="blocking", criterion_id="AC9",
           evidence_requirement_id="BINARY_COMPAT", text="Required external evidence is unavailable.")
EXPECT = {"AC9": "BINARY_COMPAT"}
DIRECTIVE = "AC9 [external: BINARY_COMPAT]"


def review_state():
    binding = dict(diff_hash="new", task_id="F001")
    review = dict(binding=binding, verdict="UNVERIFIED", findings=[dict(GAP)],
                  artifact={"path": "review/report.md", "sha256": "one"})
    run = dict(deepcopy(review), role="code_reviewer", stage="final-review", binding=dict(binding, stage="final-review"))
    security = dict(deepcopy(run), role="security_reviewer", verdict="APPROVED", findings=[],
                    artifact={"path": "security/report.md", "sha256": "two"})
    data = dict(stage="BLOCKED", resume_stage="FINAL_REVIEW", verified_candidate="new", external_evidence=dict(EXPECT),
                events=[dict(code="review_evidence", **{"from": "FINAL_REVIEW"})],
                approvals={"baseline": {"binding": {"scope": {"external_evidence": dict(EXPECT)}}}},
                gates=[dict(gate="BUILD", passed=True, exit_code=0, candidate="new", tests=9, evidence="green-evidence-a")],
                final_review=review, security_final_review=deepcopy(security), runs=[security, run])
    ReviewRound(data, "final", "code_reviewer", 1, "new").accept(review)
    return data


class ExternalEvidence(unittest.TestCase):
    def test_owner_request_and_criterion_have_to_name_the_same_unconfigured_requirement(self):
        cfg = {"quality": {"checks": [{"name": "BUILD"}]}}
        spec = "## Acceptance criteria\n- " + DIRECTIVE
        self.assertEqual(acceptance.external_requirements(cfg, DIRECTIVE, spec), EXPECT)
        for source, body in [("", spec), (DIRECTIVE, ""), (DIRECTIVE, spec.replace("AC9", "AC8")),
                             (DIRECTIVE, spec + "\n" + DIRECTIVE), (DIRECTIVE, spec + " [check: BUILD]"),
                             (DIRECTIVE.replace("BINARY_COMPAT", "BUILD"), spec.replace("BINARY_COMPAT", "BUILD"))]:
            with self.subTest(body=body), self.assertRaises(Blocked):
                acceptance.external_requirements(cfg, source, body)

    def test_only_a_bound_gap_is_eligible_and_the_original_verdict_survives(self):
        data = review_state()
        self.assertTrue(owner.eligible(data))
        self.assertTrue(owner.eligible(deepcopy(data)))
        self.assertEqual(data["final_review"]["verdict"], "UNVERIFIED")
        self.assertIn("final_finding_registry", approval_digests(data, "final"))
        self.assertFalse(owner.eligible(dict(data, security_final_review=None)))
        self.assertFalse(owner.eligible(dict(data, external_evidence={})))
        self.assertFalse(owner.eligible(dict(data, approvals={})))
        self.assertFalse(owner.eligible(dict(data, verified_candidate="other")))
        data["finding_registry"]["final"]["code_reviewer"]["entries"][0]["candidate"] = "old"
        self.assertFalse(owner.eligible(data))

    def test_no_relabelling_no_old_text_and_no_false_evidence_links(self):
        for change in [dict(kind="defect"), dict(kind="security_defect"), dict(kind="unknown"),
                       dict(security=True), dict(text="Evidence shows data loss"), dict(edits=["src/app.py"]),
                       dict(criterion_id="AC7"), dict(evidence_requirement_id="STALE"), dict(severity="note")]:
            data = review_state()
            for review in (data["final_review"], data["runs"][-1]):
                review["findings"][0].update(change)
            self.assertFalse(owner.eligible(data), change)
        for change in (dict(kind="other"), dict(evidence_requirement_id=None),
                       dict(criterion_id=""), dict(text="evidence proves a defect"), dict(edits=["a"])):
            with self.assertRaises(Blocked):
                validate_findings([dict(GAP, **change)])
        with self.assertRaises(Blocked):
            validate_findings([dict(GAP, security=True)], security=True)
        old = [{"text": "Missing external evidence.", "severity": "blocking"}]
        self.assertEqual(validate_findings(old), old)
        data = review_state()
        data["final_review"]["findings"] = data["runs"][-1]["findings"] = old
        self.assertFalse(owner.eligible(data))

    def test_a_failed_missing_or_stale_gate_has_no_exception(self):
        for field, value in [("passed", False), ("skipped", 1), ("exit_code", 1), ("exit_code", False),
                             ("failures", 1), ("errors", 1), ("candidate", "old"), ("missing", True)]:
            data = review_state()
            data["gates"][0][field] = value
            self.assertFalse(owner.eligible(data), field)
        data = review_state()
        data["gates"][0].pop("exit_code")
        self.assertFalse(owner.eligible(data))
