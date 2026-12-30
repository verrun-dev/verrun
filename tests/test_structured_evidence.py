"""A reviewer cannot create a new owner exception by labelling prose."""
from copy import deepcopy
import json
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from test_auto_run import AutoRun
from verrun import __version__, commit
from verrun.contract import acceptance
from verrun.invariants import facets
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
        earlier = dict(data["runs"][-1], verdict="CHANGES_REQUIRED")
        self.assertFalse(owner.eligible(dict(data, runs=[earlier] + data["runs"])))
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


class ExternalApproval(AutoRun):
    def awaiting_owner(self):
        self.providers.detail.update(risk="security", pipeline="standard")
        original = self.providers.invoke
        build = self.gates.green

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            item = result.data
            if item["stage"] == "refine":
                item["report"] = item["report"].replace("## Acceptance criteria\n",
                                                       "## Acceptance criteria\n- " + DIRECTIVE + "\n")
            if item["stage"] == "final-review" and role == "code_reviewer":
                self.assertIn("BINARY_COMPAT", prompt)
                item.update(verdict="UNVERIFIED", findings=[GAP])
            return result

        self.gates.green = lambda *args: [dict(row, exit_code=0, tests=2, skipped=0) for row in build(*args)]
        self.providers.invoke = invoke
        code, output = self.auto("new", "bug", "Keep path encoding stable\n" + DIRECTIVE, "--auto")
        state = self.state()
        self.assertEqual(state["stage"], "BLOCKED", output)
        self.assertTrue(owner.eligible(state), output)
        self.assertIn("approve F001", output)
        self.terminal = True

    def test_reopen_terminal_decision_preserves_unverified_without_another_call(self):
        self.awaiting_owner()
        calls = self.stages()
        self.look = "\n"
        self.auto("approve", "F001")
        self.assertFalse(self.committed())
        self.look = "approve F001\n"
        code, output = self.auto("approve", "F001")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages(), calls)
        approval = self.state()["approvals"]["final"]
        self.assertEqual(approval["review_verdict"], "UNVERIFIED")
        self.assertEqual(approval["engine"], {"version": __version__, **facets.in_force()})
        self.assertNotIn("engine", approval["binding"])
        self.assertIn("UNVERIFIED", self.git("show", "--format=%B", "-s", "verrun/F001"))
        self.assertIn("UNVERIFIED", self.ok("report", "F001"))
        flow = self.flow()
        self.assertEqual(commit.plan(flow)["existing"], self.git("rev-parse", "verrun/F001"))
        flow.data["finding_registry"]["final"]["code_reviewer"]["entries"][0]["candidate"] = "old"
        with self.assertRaises(Blocked):
            commit.plan(flow)

    def test_replaced_checkpoint_is_neither_approved_nor_overwritten(self):
        self.awaiting_owner()
        checkpoint = self.flow().state.file
        before = checkpoint.read_bytes()
        calls = self.stages()
        accept = owner.accept
        for target in ("external_evidence", "finding_registry", "edits"):
            with self.subTest(target=target):
                checkpoint.write_bytes(before)
                replacement = self.state()
                replacement[target].clear()
                raw = json.dumps(replacement).encode()

                def answering(flow, *, terminal, ask):
                    def change_during_confirmation(question):
                        checkpoint.write_bytes(raw)
                        return "approve F001"
                    return accept(flow, terminal=terminal, ask=change_during_confirmation)

                with patch.object(owner, "accept", answering):
                    code, output = self.auto("approve", "F001")
                self.assertNotEqual(code, 0, output)
                self.assertIn("Candidate or evidence changed during confirmation", output)
                self.assertFalse(self.committed())
                self.assertEqual(checkpoint.read_bytes(), raw)
                self.assertEqual(self.stages(), calls)
