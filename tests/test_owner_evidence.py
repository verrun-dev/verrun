"""A terminal can accept missing external evidence, without reclassifying a review."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun.core import Blocked
from verrun.workflow_steps import owner_evidence as owner


def checkpoint():
    review = dict(binding={"diff_hash": "candidate"}, verdict="UNVERIFIED", changes=[],
                  artifact={"path": "review/report.md", "sha256": "abc"},
                  findings=[{"text": "No external probe result was recorded", "severity": "blocking"}])
    run = dict(deepcopy(review), stage="final-review", role="code_reviewer",
               binding={"diff_hash": "candidate", "stage": "final-review"})
    return dict(stage="BLOCKED", resume_stage="FINAL_REVIEW", verified_candidate="candidate",
                events=[{"from": "FINAL_REVIEW", "code": "review_evidence"}], approvals={},
                gates=[dict(gate="UNIT", passed=True, candidate="candidate", evidence="green-evidence-a", tests=2)],
                final_review=review, runs=[run])


class OwnerEvidence(unittest.TestCase):
    def test_matching_green_and_original_code_review_required(self):
        self.assertTrue(owner.eligible(checkpoint()))
        for k, v in [("stage", "PAUSED"), ("pending_scope", {"path": "x"}), ("stale", True),
                     ("security_final_review", {"verdict": "UNVERIFIED"}),
                     ("security_final_review", {"verdict": "CHANGES_REQUIRED"}),
                     ("resume_stage", "PLAN_REVIEW"), ("verified_candidate", "other"),
                     ("blocking_review", {"verdict": "CHANGES_REQUIRED"}), ("runs", []), ("events", [])]:
            self.assertFalse(owner.eligible(dict(checkpoint(), **{k: v})), k)

    def test_unverified_does_not_excuse_a_code_or_security_defect(self):
        for field, value in [("verdict", "CHANGES_REQUIRED"), ("changes", ["fix null handling"]),
                             ("findings", [dict(severity="blocking", text="Missing null check")]),
                             ("findings", [dict(severity="note", security=True, text="Credential leak")]),
                             ("open_finding_ids", ["B1"]), ("test_changes", True)]:
            d = checkpoint()
            d["final_review"][field] = d["runs"][0][field] = value
            self.assertFalse(owner.eligible(d), field)

    def test_no_missing_or_skipped_checks_and_no_other_reviewer(self):
        for field, value in [("passed", False), ("skipped", 1), ("missing", True),
                             ("candidate", "other"), ("tests", 0), ("errors", 1)]:
            d = checkpoint()
            d["gates"][0][field] = value
            self.assertFalse(owner.eligible(d), field)
        d = checkpoint()
        d["runs"][0]["role"] = "security_reviewer"
        self.assertFalse(owner.eligible(d))

    def test_never_automatic(self):
        ask = Mock()
        with self.assertRaises(Blocked):
            owner.accept(None, terminal=False, ask=ask)
        ask.assert_not_called()

    def test_commit_keeps_the_original_attribution_derivations_and_trailers(self):
        flow = self.flow()
        approval = {"actor": owner.OWNER, "exception": "external_evidence", "review_verdict": "UNVERIFIED"}
        flow.data["approvals"]["final"] = approval
        flow.has_approval = Mock(return_value=True)
        message = "\n".join(["Subject", "", "Summary", "", owner.NOTE, "", "Derived by task", "",
                             owner.commit.ATTRIBUTION, "Verrun-Task: F004", "Verrun-Candidate: hash", ""])
        planned = {"message": message}
        owner.commit_note(flow, planned)
        self.assertEqual(planned["message"], message)
        for change in ({"actor": "automatic"}, {"exception": None}, {"review_verdict": "APPROVED"}):
            with patch.dict(approval, change), self.assertRaises(Blocked):
                owner.commit_note(flow, planned)
        with self.assertRaises(Blocked):
            owner.commit_note(flow, {"message": message.replace(owner.NOTE, "No exception")})
        flow.has_approval.return_value = False
        with self.assertRaises(Blocked):
            owner.commit_note(flow, planned)

    def flow(self):
        return SimpleNamespace(task={"id": "F004"}, data=checkpoint(), state=Mock())

    @patch.object(owner, "checked", return_value=({"diff_hash": "candidate"}, "review"))
    def test_only_explicit_matching_task(self, checked):
        for answer in ("", "yes", "approve F003", "y", "commit"):
            flow = self.flow()
            self.assertFalse(owner.accept(flow, terminal=True, ask=lambda _: answer))
            flow.state.save.assert_not_called()
            self.assertEqual(flow.data, checkpoint())
        flow = self.flow()
        self.assertTrue(owner.accept(flow, terminal=True, ask=lambda _: "approve F004"))
        self.assertEqual(flow.data["stage"], "COMPLETED")
        self.assertEqual(flow.data["final_review"], checkpoint()["final_review"])
        self.assertEqual(flow.data["approvals"]["final"]["exception"], "external_evidence")
        flow.state.save.assert_called_once_with()

    @patch.object(owner, "checked", side_effect=[({"diff_hash": "a"}, "r"), ({"diff_hash": "b"}, "r")])
    def test_changed_evidence_while_reading_stops(self, checked):
        flow = self.flow()
        with self.assertRaises(Blocked):
            owner.accept(flow, terminal=True, ask=lambda _: "approve F004")
        flow.state.save.assert_not_called()
        self.assertEqual(flow.data, checkpoint())
