"""The real task commands, with synthetic model responses and checks."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_auto_run as auto
import test_test_updates as updates
from verrun import delivery, main, views
from verrun.cli_commands import batch_order
from verrun.core import Blocked, load_config
from verrun.policy import approval_points
from verrun.rules import OWNER


class ProjectApprovalsTest(auto.AutoRun):
    def project(self, points="[]", table=""):
        path = self.root / ".verrun/verrun.toml"
        text = path.read_text().replace("[verrun]", f"[verrun]\nask_at = {points}", 1)
        path.write_text(text + ("\n[strictness]\n" + table + "\n" if table else ""))
        self.git("add", "-f", "--", ".verrun/verrun.toml")
        self.git("commit", "-qm", "Set project gates")
        return path

    def test_required_plan_promotes_fast_and_request_adds_final(self):
        self.project('["plan"]')
        self.terminal, self.answer = True, "commit"
        code, output = self.auto(*auto.NEW, "--ask-at", "final")
        self.assertEqual((code, self.committed()), (0, True), output)
        self.assertEqual([k for k, _, _ in self.asked], ["plan", "final"])
        self.assertEqual(self.state()["pipeline"], "standard")
        self.assertEqual(self.actors()["plan"], OWNER)
        self.assertEqual(self.actors()["final"], OWNER)
        self.assertNotEqual(self.actors()["baseline"], OWNER)

    def test_no_terminal_waits_and_resumes_with_real_approval(self):
        self.project('["scope"]')
        code, output = self.auto(*auto.NEW)
        self.assertEqual((code, self.actors(), self.asked), (main.STOPPED, {}, []), output)
        self.assertIn("Project policy requires owner approval", output)
        self.assertEqual(self.stages(), ["refine"])
        self.terminal = True
        self.ok("resume", "F001", "--auto")
        self.assertEqual(self.actors()["baseline"], OWNER)
        self.assertTrue(self.committed())

    def test_guided_waits_at_final(self):
        self.project(table='profile = "standard"')
        code, output = self.auto(*auto.NEW)
        self.assertEqual((code, self.state()["stage"]), (main.STOPPED, "FINAL_APPROVAL_REQUIRED"), output)
        self.assertFalse(self.committed())
        self.assertNotIn("final", self.actors())
        self.terminal, self.answer = True, "commit"
        self.ok("resume", "F001", "--auto")
        self.assertEqual(self.actors()["final"], OWNER)

    def test_personal_settings_can_tighten_only(self):
        file = self.project(table='profile = "flow"')
        local = file.with_name("verrun.local.toml")
        local.write_text('[strictness]\napprovals = "guided"\n')
        self.assertEqual(approval_points.required_points(load_config(file)), ("final",))
        local.write_text('[strictness]\nallow_skipped_tests = true\n')
        with self.assertRaisesRegex(Blocked, "lower"):
            load_config(file)

    def test_typo_is_detected_at_load(self):
        file = self.project('["approved"]')
        with self.assertRaisesRegex(Blocked, "ask_at"):
            load_config(file)

    def test_flow_promotes_fast_and_keeps_review_for_test_update(self):
        self.project(table='profile = "flow"')
        self.providers.detail["test_updates"] = [dict(updates.TerminalTest.UPDATE)]
        code, output = self.auto(*auto.NEW)
        self.assertEqual((code, self.asked, self.committed()), (0, [], True), output)
        self.assertIn("plan", self.stages())
        self.assertIn("final-review", self.stages())
        self.assertNotIn(OWNER, self.actors().values())
        self.assertEqual(self.state()["approvals"]["baseline"]["binding"]["strictness"], {"profile": "flow"})

    def test_manual_asks_about_the_actual_plan_even_if_fast_is_permitted(self):
        self.project(table='profile = "flow"\napprovals = "manual"')
        self.providers.detail.update(pipeline="standard", risk="normal")
        self.terminal, self.answer = True, "commit"
        code, output = self.auto(*auto.NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.actors(), dict.fromkeys(("baseline", "plan", "final"), OWNER))

    def test_flow_does_not_pause_just_for_sixteen_files(self):
        self.project(table='profile = "flow"')
        self.providers.detail["implementation_files"] = [
            *self.providers.detail["implementation_files"], *(f"shop-dsl/src/main/kotlin/Extra{i}.kt" for i in range(14))]
        code, output = self.auto(*auto.NEW)
        self.assertEqual((code, self.asked, self.committed()), (0, [], True), output)
        self.assertEqual(len(self.state()["refinement"]["implementation_files"]), 15)
        flow = self.flow()
        with patch.object(flow, "diff_text", side_effect=AssertionError("the checkout may already contain this change")):
            flow.prepare(write=False)
            self.assertTrue(flow.has_approval("final"))
        self.assertTrue(delivery.verified_delivery(flow))
        self.assertNotIn("CHANGELOG.md", flow.read_artifact(flow.data["exported_diff"]))
        approval = flow.data["approvals"]["final"]["binding"]
        self.assertIs(approval["changelog_entry"], False)
        for claim in (0, True):
            with self.subTest(claim=claim):
                approval["changelog_entry"] = claim
                self.assertFalse(flow.has_approval("final"))
        flow.state.save()
        self.assertIsNone(delivery.verified_delivery(self.flow()))
        stamp = views.status(self.flow())["strictness"]
        self.assertEqual((stamp["claim"], stamp["ran"]["changelog"]), ("unverified", "unknown"))

    def test_approval_without_commit_names_the_next_command_in_a_queue(self):
        self.project('["final"]')
        self.terminal = True
        code, output = self.auto(*auto.NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (main.STOPPED, "COMPLETED", False), output)
        flow = self.flow()
        with self.assertRaisesRegex(Blocked, "commit F001.*run-all"):
            batch_order.prove(self.root, flow.state.directory.parent, flow.cfg, {"id": "F001"},
                              flow.data["baseline"]["commit"])
        self.assertFalse(self.committed())

    def test_guided_still_asks_about_a_large_scope(self):
        cfg = {"strictness": {"profile": "flow", "approvals": "guided"}}
        self.assertEqual(approval_points.limit(cfg, 15), 15)

    def test_invalid_shared_policy_cannot_be_masked_by_a_local_override(self):
        with self.assertRaisesRegex(Blocked, "table"):
            approval_points.with_local("flow", {"approvals": "manual"})

    def test_flow_respects_custom_threshold(self):
        self.project(table='profile = "flow"\nmax_files = 1')
        code, output = self.auto(*auto.NEW)
        self.assertEqual((code, self.actors()), (main.STOPPED, {}), output)
        self.assertIn("more than 1 file", output)

    def test_flow_never_waives_a_budget_stop(self):
        self.project(table='profile = "flow"')
        code, output = self.auto(*auto.NEW, "--max-calls", "2")
        self.assertEqual((code, self.actors(), self.committed()), (main.STOPPED, {}, False), output)
        self.assertLessEqual(len(self.stages()), 2)

    def test_strict_rejects_missing_red_or_changelog(self):
        cfg = load_config(self.project(table='profile = "strict"'))
        self.assertEqual(approval_points.required_points(cfg), ("scope", "plan", "final"))
        planned = cfg["pipelines"]["standard"]
        with self.assertRaisesRegex(Blocked, "red verification"):
            approval_points.check(cfg, planned, {"verification": "green"})
        with self.assertRaisesRegex(Blocked, "CHANGELOG.md"):
            approval_points.check(cfg, planned, {"verification": "red"})

    def test_changelog_requires_content_in_the_addition(self):
        diff = "--- a/CHANGELOG.md\n+++ b/CHANGELOG.md\n@@ -1 +1 @@\n-old entry\n"
        self.assertFalse(approval_points.changelog_entry(diff + "+   \n"))
        self.assertTrue(approval_points.changelog_entry(diff + "+- Support input files.\n"))

    def test_headers_in_code_and_additions_to_other_files_are_not_changelog_entries(self):
        other = "--- a/src/code.py\n+++ b/src/code.py\n@@ -1 +1,2 @@\n--- a/CHANGELOG.md\n+++ b/CHANGELOG.md\n+text\n"
        log = "--- a/CHANGELOG.md\n+++ b/CHANGELOG.md\n@@ -1 +1 @@\n-old\n"
        self.assertFalse(approval_points.changelog_entry(other))
        self.assertFalse(approval_points.changelog_entry(log + "+  \n" + other))
        self.assertTrue(approval_points.changelog_entry(other + log + "+- Refactor command.\n"))
