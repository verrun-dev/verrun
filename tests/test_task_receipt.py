"""The selected profile is never substituted for saved proof, even after an engine or policy change."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_commit as delivery
from verrun import commit, task_summary
from verrun.policy import receipt


class ReceiptTest(delivery.Committing):
    def candidate(self):
        original = self.gates.green

        def counted(*args):
            return [dict(r, tests=2, skipped=0, failures=0, errors=0) for r in original(*args)]

        with patch.object(self.gates, "green", side_effect=counted):
            self.completed()
        flow = self.flow()
        for entry in flow.data["approvals"].values():
            entry["binding"]["strictness"] = {"profile": "standard"}
        return flow

    def test_the_archive_drives_summary_json_commit_and_comparison_with_no_further_build_or_model(self):
        flow = self.candidate()
        flow.data["strictness"] = {"profile": "strict"}
        flow.state.save()
        before = list(self.providers.calls), list(self.gates.calls)
        info = json.loads(self.ok("status", "F001", "--json"))
        self.assertEqual(set(info), {"tasks"})
        label = info["tasks"][0]["strictness"]
        self.assertEqual(label["claim"], "standard", label)
        self.assertEqual(label["ran"], {
            "planning": "reviewed-plan", "verification": "red", "review": "cross-provider",
            "owner_approvals": ["baseline", "final", "plan"], "files": 2, "test_updates": 0,
            "skipped_tests": 0, "changelog": "unknown"})
        self.ok("commit", "F001")
        sha = self.git("rev-parse", delivery.BRANCH)
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Verrun-Strictness,valueonly)", sha),
                         "standard (chosen standard)")
        self.assertEqual(self.state()["engine_commit"]["strictness"], label)
        self.assertIn("\n".join(receipt.lines(label)), (flow.state.directory / "SUMMARY.md").read_text())
        self.assertEqual(commit.compare(self.root, flow.data, sha)["strictness"], label)
        self.assertNotIn("strictness", commit.compare(self.root, flow.data, self.git("rev-parse", "HEAD")))
        self.assertEqual(before, (self.providers.calls, self.gates.calls))

    def test_only_bound_checks_count_and_even_flow_can_require_a_person(self):
        flow = self.candidate()
        data = flow.data
        final = data["approvals"]["final"]["binding"]
        final.update(strictness={"profile": "strict"}, changelog_entry=True)
        self.assertEqual(commit.strictness_receipt(data)["claim"], "strict")
        for what, change in (
            ("plan", lambda d: d["reviews"][d["plan_review_round"]]["architect"]["binding"].update(plan_hash="old")),
            ("review", lambda d: d["final_review"]["binding"].update(diff_hash="old")),
            ("separation", lambda d: d["role_providers"].update(developer=d["role_providers"]["code_reviewer"])),
            ("RED", lambda d: d.pop("red_test_text")),
            ("skipped", lambda d: d["gates"][-1].update(skipped=2)),
            ("obsolete GREEN", lambda d: d["gates"].append(dict(d["gates"][-1], passed=False,
                                                                  evidence="green-evidence-failed"))),
            ("no count", lambda d: d["gates"][-1].pop("skipped")),
            ("changelog", lambda d: d["approvals"]["final"]["binding"].update(changelog_entry=False)),
            ("candidate", lambda d: d["edits"].update({"extra": "unapproved"})),
            ("source", lambda d: d["baseline"].update(commit="old")),
        ):
            with self.subTest(what=what):
                changed = deepcopy(data)
                change(changed)
                self.assertEqual(commit.strictness_receipt(changed)["claim"], "unverified")
        final.update(strictness={"profile": "flow"}, required_approvals=["scope", "plan"])
        data["approvals"]["plan"]["actor"] = "automatic"
        label = commit.strictness_receipt(data)
        self.assertEqual(label["claim"], "unverified")
        self.assertEqual(label["required_approvals"], ["scope", "plan"])
        self.assertIn("owner approves plan", label["shortfalls"][0])

    def test_preserve_requires_a_complete_non_reduced_inventory_for_this_candidate(self):
        data = self.candidate().data
        for entry in data["approvals"].values():
            entry["binding"]["scope"]["verification"] = "preserve"
            entry["binding"]["strictness"] = {"verification": "preserve"}
        self.assertEqual(commit.strictness_receipt(data)["claim"], "unverified")
        inventory = data["gates"][-1]["baseline_inventory"] = {"added": {}, "reduced": []}
        self.assertEqual(commit.strictness_receipt(data)["ran"]["verification"], "preserve")
        inventory["reduced"] = ["missing a test"]
        self.assertEqual(commit.strictness_receipt(data)["claim"], "unverified")

    def test_no_final_review_is_a_distinct_owner_decision_and_never_an_approval_by_a_model(self):
        data = self.candidate().data
        final = data["approvals"]["final"]["binding"]
        final["strictness"] = {"review": "none"}
        final.pop("final_review")
        data.pop("final_review")
        self.assertEqual(commit.strictness_receipt(data)["claim"], "unverified")
        final["final_review_skipped"] = True
        label = commit.strictness_receipt(data)
        self.assertEqual((label["claim"], label["ran"]["review"]), ("custom", "none"))
        summary = task_summary.render(data, None)
        self.assertIn("Model final review skipped", summary)
        self.assertNotIn("Final review approved", summary)
        data["approvals"]["final"]["actor"] = "automatic"
        self.assertEqual(commit.strictness_receipt(data)["claim"], "unverified")

    def test_no_retroactive_label_or_silent_approval_before_the_first_decision(self):
        cfg = {"strictness": {"profile": "flow"}}
        self.assertEqual(commit.strictness_receipt({"stage": "BACKLOG"}, cfg)["claim"], "unverified")
        self.assertIsNone(commit.strictness_receipt({"stage": "COMPLETED"}, cfg))
        self.assertIsNone(commit.strictness_receipt({"required_approvals": ["scope"]}))
        self.assertIsNone(commit.strictness_receipt({"stage": "BACKLOG"}))
