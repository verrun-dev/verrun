"""The checkout workflow is a preference. The task and team still decide what is safe."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_auto_run as auto
import test_fast_flow as fast
import test_managed_feature as managed
from verrun.core import Blocked, load_config
from verrun.features import private
from verrun.workflow_steps.workflow_preference import apply


class WorkflowSelection(fast.FastFlow):
    def test_auto_is_read_only_and_listed_without_a_model(self):
        local = self.root / ".verrun/verrun.local.toml"
        before = local.read_bytes() if local.exists() else None
        self.assertIn("config workflow", self.ok("config"))
        for args in ((), ("auto",)):
            summary = self.ok("config", "workflow", *args)
            for name in ("auto", "standard", "fast", "GREEN", "refactor", "config profile"):
                self.assertIn(name, summary)
        self.assertEqual(local.read_bytes() if local.exists() else None, before)
        self.assertEqual(self.stages(), [])

    def test_selected_steps_run_to_a_local_commit_and_keep_the_proof(self):
        self.providers.detail.update(pipeline="standard")
        self.ok("config", "workflow", "fast")
        self.terminal, self.answer = True, "commit"
        self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"])
        self.assertEqual(self.state()["pipeline"], "fast")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertTrue(self.git("rev-parse", "--verify", "refs/heads/verrun/F001"))

    def test_risk_escalates_fast_without_repeating_refinement(self):
        self.ok("config", "workflow", "fast")
        self.providers.detail.update(risk="normal")
        self.registered()
        self.assertEqual(self.state()["pipeline"], "standard")
        self.assertEqual(len(self.state()["runs"]), 1)

    def test_explicit_choice_overrides_preference_and_persists_when_preference_changes(self):
        self.ok("config", "workflow", "standard")
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("refine", "F001", "--pipeline", "fast")
        self.ok("config", "workflow", "auto")
        self.assertEqual(self.flow().pipeline, "fast")

    def test_custom_preference_is_local_and_can_be_reset_after_rename(self):
        shared = self.root / ".verrun/verrun.toml"
        before = shared.read_bytes()
        shared.write_bytes(before + b'\n[pipelines.paired]\nworkflow = "tdd"\n')
        self.ok("config", "workflow", "paired")
        self.registered()
        self.assertEqual(self.state()["pipeline"], "paired")
        shared.write_bytes(before)
        with self.assertRaisesRegex(Blocked, "workflow auto"):
            load_config(shared)
        self.ok("config", "workflow", "auto")
        self.assertNotIn("preferred_pipeline", load_config(shared)["verrun"])

    def test_team_minimum_stays_in_force_even_when_selected_later(self):
        self.ok("config", "workflow", "fast")
        self.ok("config", "profile", "strict")
        self.assertIn("unavailable", self.ok("config", "workflow"))
        with self.assertRaisesRegex(Blocked, "plan"):
            self.cli("config", "workflow", "fast")
        cfg = load_config(self.root / ".verrun/verrun.toml")
        self.assertEqual(apply(cfg, {"kind": "bug"}, self.providers.detail)["pipeline"], "standard")

    def test_shared_preference_and_bad_local_selection_are_refused(self):
        shared = self.root / ".verrun/verrun.toml"
        with self.assertRaises(Blocked):
            self.cli("config", "workflow", "typo")
        self.assertNotIn("preferred_pipeline", load_config(shared)["verrun"])
        shared.write_text(shared.read_text().replace("[verrun]", '[verrun]\npreferred_pipeline = "fast"'))
        with self.assertRaisesRegex(Blocked, "Only verrun.local"):
            load_config(shared)

    def test_fast_preference_cannot_remove_the_plan_for_cross_module_red(self):
        self.ok("config", "workflow", "fast")
        cfg = load_config(self.root / ".verrun/verrun.toml")
        cfg["quality"]["modules"] = ["one", "two"]
        detail = dict(self.providers.detail, verification="red", test_files=["one/test", "two/test"])
        self.assertEqual(apply(cfg, {"kind": "bug"}, detail)["pipeline"], "standard")


class WorkflowConsent(auto.Consenting):
    def test_saved_steps_cannot_authorize_a_reviewer(self):
        self.local('[verrun]\nsubscription_confirmed = true\npreferred_pipeline = "fast"\n')
        self.providers.detail.update(pipeline="standard")
        self.refined()
        self.assertEqual(self.state()["pipeline"], "fast")
        self.stopped_for_setup("run", "F001", "--auto", stage="REFINED")
        self.assertEqual(self.state()["approvals"], {})
        self.assertNotIn("claude", {provider for _, provider, _ in self.providers.seen})


class PrivateWorkflow(managed.Fixture):
    prepare = managed.PrivateTest.prepare

    def test_preference_reaches_the_clone_without_consent_and_is_bound_on_resume(self):
        self.cfg["verrun"]["preferred_pipeline"] = "fast"
        self.prepare()
        self.assertEqual(self.active["verrun"]["preferred_pipeline"], "fast")
        self.assertNotIn("subscription_confirmed", (self.target / self.local).read_text())
        self.cfg["verrun"]["preferred_pipeline"] = "standard"
        with self.assertRaisesRegex(Blocked, "workflow"):
            private.restore(self.root, self.target, self.cfg)


if __name__ == "__main__":
    unittest.main()
