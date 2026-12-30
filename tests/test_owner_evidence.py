"""A terminal can accept missing external evidence, without reclassifying a review."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun.core import Blocked
from verrun.workflow_steps import owner_evidence as owner


from verrun.review_tracking import ReviewRound


GAP = dict(kind="external_evidence_gap", severity="blocking", criterion_id="AC9",
           evidence_requirement_id="BINARY_COMPAT", text="Required external evidence is unavailable.")
EXPECT = {"AC9": "BINARY_COMPAT"}
DIRECTIVE = "AC9 [external: BINARY_COMPAT]"


def checkpoint():
    binding = dict(diff_hash="new", task_id="F004")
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


class OwnerEvidence(unittest.TestCase):
    def test_only_a_stated_external_gap_can_be_accepted(self):
        gap = "No external probe result was recorded."
        legacy = ("AC3 (and the javap part of AC1): GREEN lists only diff checks, Maven on JDK 17 and 11, "
                  "and CONSUMERS. No legacy or expiry probe, javap comparison or replay probe result exists, "
                  "and OrderClientTest calls no billing API, so linkage of 2.1.0-compiled billing callers is unproven.")
        for text in (gap, legacy, "Missing external evidence.", "External verification results are unavailable."):
            d = checkpoint()
            findings = [{"text": text, "severity": "blocking"}, {"text": "Optional cleanup", "severity": "note"}]
            d["final_review"]["findings"] = d["runs"][-1]["findings"] = findings
            self.assertFalse(owner.eligible(d), text)
        for text in ("Evidence proves data loss", "The probe failed", "A linkage error occurs at runtime",
                     "Missing evidence of a null check", "javap shows removal of the required public API",
                     "Unverified code crashes on empty input", gap + " The new code fails on empty input.",
                     legacy + " This is also a production bug.", legacy.replace("unproven", "broken")):
            d = checkpoint()
            d["final_review"]["findings"][0]["text"] = d["runs"][-1]["findings"][0]["text"] = text
            self.assertFalse(owner.eligible(d), text)
        for findings in ([], [{"text": gap, "severity": "note"}], [{"text": gap, "severity": "blocking",
                                                                    "edits": ["src/Api.java"]}],
                         [{"text": gap, "severity": "blocking"}, {"text": "Fix overflow", "severity": "blocking"}]):
            d = checkpoint()
            d["final_review"]["findings"] = d["runs"][-1]["findings"] = findings
            self.assertFalse(owner.eligible(d), findings)

    def test_security_approval_matches_its_own_original_run_on_the_same_candidate(self):
        d = checkpoint()
        security = d["security_final_review"]
        self.assertTrue(owner.eligible(d))
        previous = d["runs"].pop(0)
        self.assertFalse(owner.eligible(d))
        d["runs"].insert(0, previous)
        for change in ({"binding": {"diff_hash": "other"}}, {"artifact": d["final_review"]["artifact"]},
                       {"verdict": "CHANGES_REQUIRED"}, {"findings": [{"severity": "blocking", "text": "Fix"}]}):
            with patch.dict(d["runs"][0], change):
                self.assertFalse(owner.eligible(d))
        d.pop("security_final_review")
        self.assertFalse(owner.eligible(d))

    def test_inconsistent_state_or_later_failure_never_reuses_a_passing_build(self):
        for change in ({"engine_commit": {"sha": "committed"}}, {"approvals": {"final": {"actor": "auto"}}},
                       {"finding_registry": {"final": {"code_reviewer": {"entries": [{"status": "open"}]}}}}):
            self.assertFalse(owner.eligible(dict(checkpoint(), **change)))
        for change in ({"tests": -1}, {"tests": "2"}, {"tests": True}, {"reason": "missing runtime"},
                       {"failure_details": [{"type": "AssertionError"}]}, {"exit_code": 1}):
            d = checkpoint()
            d["gates"][0].update(change)
            self.assertFalse(owner.eligible(d), change)
        d = checkpoint()
        d["gates"].append(dict(d["gates"][0], passed=False, evidence="green-evidence-new"))
        self.assertFalse(owner.eligible(d))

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
        d["runs"][-1]["role"] = "security_reviewer"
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
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.json"
        path.write_text("{}")
        return SimpleNamespace(task={"id": "F004"}, data=checkpoint(), state=Mock(file=path))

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
