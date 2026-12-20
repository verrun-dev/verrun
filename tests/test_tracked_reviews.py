"""Review attempts keep separate obligations for each reviewer and bind the evidence at approval."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, State, load_config
from verrun.review_tracking import approval_digests
from verrun.workflow import Workflow

FINAL, CODE, SECURITY = "final-review", "code_reviewer", "security_reviewer"
ISSUE = {"text": "Missing empty input check", "severity": "blocking", "edits": ["src/calc.py"]}
CLOSED = {"id": "CR-001", "status": "resolved", "evidence": "Verified the empty input test."}


class TrackedReviewsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001"}
        self.flow = Workflow(root, cfg, task, State(root / ".verrun/local/F001", task), None, None)
        self.data = self.flow.data
        self.data.update(verified_candidate="first", baseline={"commit": "base", "fingerprint": "source"},
                         plan={"sha256": "plan-v1"})
        self.binding = {**self.flow.binding(diff=True), "stage": FINAL}
        self.artifact = self.flow.artifact("final-review/report.md", "Evaluation\n")
        self.cached = self.flow.state.directory / "deliverables/review.json"

    def answer(self, **fields):
        return {**self.binding, "report": "Evaluation\n", "changes": [], "verdict": "APPROVED", **fields}

    def review(self, role=CODE, stage=FINAL, **fields):
        return self.flow.track_review(stage, role, self.answer(**fields))

    def next_round(self):
        self.review(findings=[ISSUE])
        self.data.update(verified_candidate="second", correction_history=[{"round": 1}], review_corrections=1)
        return self.flow.schema_for(FINAL, (), role=CODE)

    def test_plan_and_final_security_reviews_do_not_share_ids_or_approvals(self):
        self.review(SECURITY, "review", findings=[{**ISSUE, "security": True}])
        self.data.update(plan_revisions=1, plan={"sha256": "plan-v2"})
        self.assertIn("SR-001", self.flow.review_round("rereview", SECURITY).context())
        self.assertNotIn("SR-001", self.flow.review_round("rereview", "architect").context())
        self.review(SECURITY, "rereview", previous_findings=[dict(CLOSED, id="SR-001")])
        plan = approval_digests(self.data, "plan")
        self.assertIn("plan_finding_registry", plan)
        self.assertNotIn("previous_findings", self.flow.schema_for(FINAL, (), role=SECURITY)["required"])
        self.review(SECURITY, findings=[ISSUE])
        self.assertEqual(approval_digests(self.data, "plan"), plan)
        with self.assertRaisesRegex(Blocked, "still has open"):
            approval_digests(self.data, "final")

    def test_invalid_answers_never_publish_and_cannot_be_replayed(self):
        schema = self.next_round()
        self.assertIn("previous_findings", schema["required"])
        for fields in ({}, {"previous_findings": []}, {"previous_findings": [CLOSED, CLOSED]},
                       {"previous_findings": [dict(CLOSED, id="SR-001")]},
                       {"previous_findings": [CLOSED], "findings": [ISSUE]},
                       {"previous_findings": [CLOSED], "findings": [dict(ISSUE, origin="decision")]}):
            with self.subTest(fields=fields):
                payload = self.answer(**fields)
                with self.assertRaises(Blocked):
                    self.flow.cache_deliverable(self.cached, payload, self.artifact, self.binding, schema, (), role=CODE)
                self.assertFalse(self.cached.exists())
                with self.assertRaises(Blocked):
                    self.flow.check_delivery(payload, payload["report"], self.binding, FINAL, (), self.artifact,
                                             role=CODE, cached=True)
        self.assertEqual(self.flow.review_round(FINAL, CODE).open[0]["id"], "CR-001")

    def test_unresolved_blocks_even_an_approval_and_preserves_the_writer_route(self):
        self.next_round()
        review = self.review(previous_findings=[dict(CLOSED, status="unresolved")],
                             findings=[{"severity": "note", "text": "Optional example"}])
        self.assertEqual(review["verdict"], "CHANGES_REQUIRED")
        self.assertEqual(review["findings"][-1], {**ISSUE, "origin": "unresolved"})
        self.assertEqual(review["open_finding_ids"], ["CR-001"])
        self.data.update(verified_candidate="third", review_corrections=2)
        self.assertIn("CR-001", self.flow.review_round(FINAL, CODE).context())
        self.review(previous_findings=[CLOSED])
        digest = approval_digests(self.data, "final")
        self.assertIn("final_finding_registry", digest)
        self.data["finding_registry"]["final"][CODE]["entries"][0]["last_evidence"] = "Different evidence"
        self.assertNotEqual(approval_digests(self.data, "final"), digest)

    def test_more_read_context_on_identical_code_cannot_drop_an_open_finding(self):
        self.review(findings=[ISSUE])
        self.data["scope_extensions"] = [{"read_context": "README.md"}]
        current = self.flow.review_round(FINAL, CODE)
        self.assertIn("CR-001", current.context())
        with self.assertRaises(Blocked):
            current.validate([], [])

    def test_retry_freezes_inputs_and_only_increments_ids_for_new_blockers(self):
        schema = self.next_round()
        payload = self.answer(previous_findings=[dict(CLOSED, evidence="Checked\n   the regression")],
                              findings=[dict(ISSUE, text="Another defect", origin="missed")])
        self.flow.cache_deliverable(self.cached, payload, self.artifact, self.binding, schema, (), role=CODE)
        saved = json.loads(self.cached.read_text())["result"]
        self.assertEqual(saved["previous_findings"][0]["evidence"], "Checked the regression")
        before = self.flow.review_round(FINAL, CODE).context()
        for _ in range(2):
            result = self.flow.check_delivery(saved, saved["report"], self.binding, FINAL, (), self.artifact,
                                              role=CODE, cached=True)
            review = self.flow.track_review(FINAL, CODE, result)
            self.assertEqual(review["open_finding_ids"], ["CR-002"])
            self.assertEqual(self.flow.review_round(FINAL, CODE).context(), before)
        # An approved scope expansion can change the candidate without using up a correction.
        self.data["verified_candidate"] = "expanded"
        current = self.flow.review_round(FINAL, CODE)
        self.assertIn("CR-002", current.context())
        self.assertNotIn("CR-001", current.context())
        # A cache key also distinguishes registries whose open texts and ID are identical.
        old = deepcopy(current.before)
        old[0]["last_evidence"] = "Changed"
        def cache_key(registry):
            return self.flow.deliverable(self.binding, {}, current.context(), schema, (), registry=registry)
        self.assertNotEqual(cache_key(old), cache_key(current.before))


if __name__ == "__main__":
    unittest.main()
