"""An optional receipt of an approved change, independent of a live checkout or a model."""
from copy import deepcopy
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_commit as delivery


class SummaryTest(delivery.Committing):
    @property
    def summary(self):
        return self.root / ".verrun/local/F001/SUMMARY.md"

    def test_final_approval_then_separate_commit_refreshes_receipt(self):
        self.refined()
        self.assertFalse(self.summary.exists())
        self.ok("run", "F001")
        text = self.summary.read_text()
        data = self.state()
        self.assertIn("F001", text)
        self.assertIn(data["refinement"]["title"], text)
        self.assertIn(data["verified_candidate"][:12], text)
        self.assertIn("candidate.diff", text)
        self.assertNotIn("Local commit", text)
        for name in data["edits"]:
            self.assertIn(name, text)
        self.assertEqual(self.summary.stat().st_mode & 0o777, 0o600)
        self.ok("commit", "F001")
        sha = self.git("rev-parse", "verrun/F001")
        receipt = self.summary.read_text()
        self.assertIn("Local commit", receipt)
        self.assertIn(sha, receipt)
        self.assertIn("verrun/F001", receipt)
        self.assertEqual(self.state()["approvals"], data["approvals"])
        self.assertEqual(self.state()["runs"], data["runs"])

    def test_summary_failure_cannot_undo_success_or_write_through_a_symlink(self):
        self.refined()
        owner = self.root / ".verrun/local/owner"
        owner.write_text("keep me")
        self.summary.symlink_to(owner)
        self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn("SUMMARY.md", self.err.getvalue())
        self.ok("commit", "F001")
        self.assertEqual(self.git("rev-parse", "verrun/F001"), self.state()["engine_commit"]["sha"])
        self.assertEqual(owner.read_text(), "keep me")

    def test_one_candidate_only_and_no_extra_model_call_or_build(self):
        from verrun import task_summary
        self.completed()
        flow = self.flow()
        saved = deepcopy(flow.data)
        with patch.object(flow, "quality_summary", side_effect=AssertionError):
            task_summary.save(flow)
        self.assertEqual(flow.data, saved)
        self.assertNotIn("SUMMARY.md", str(flow.data))
        flow.data["edits"][next(iter(flow.data["edits"]))] += "changed"
        self.summary.unlink()
        task_summary.save(flow)
        self.assertFalse(self.summary.exists())

    def test_summary_reports_review_as_literal_text_and_omits_stale_or_missing_artifacts(self):
        from verrun import task_summary
        self.completed()
        flow = self.flow()
        info = flow.artifact("review.md", "Added the lookup.\n\n![image](https://example.org)\n"
                             "Bearer ABCDEFGHIJKLMNOPQRSTUVWXYZ\n\x1b[30m")
        flow.data["final_review"]["artifact"] = info
        flow.data["approvals"]["final"]["binding"]["final_review"] = info["sha256"]
        task_summary.save(flow)
        text = self.summary.read_text()
        self.assertIn("    Added the lookup.", text)
        self.assertNotIn("\n![", text)
        self.assertNotIn("ABCDEFGHIJKLMNOP", text)
        self.assertNotIn("\x1b", text)
        flow.artifact("review.md", "changed text")
        task_summary.save(flow)
        self.assertNotIn("changed text", self.summary.read_text())
        self.assertNotIn("Added the lookup.", self.summary.read_text())
        (self.summary.parent / "review.md").unlink()
        task_summary.save(flow)
        self.assertIn("candidate.diff", self.summary.read_text())
