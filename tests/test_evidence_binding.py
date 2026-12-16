"""Saved RED and GREEN checkpoints count only under the policy they were made under.

Everything runs against a synthetic repository with fake providers and fake gates: no model, no Maven.
"""
from contextlib import redirect_stdout
from io import StringIO
import unittest

import test_resilience as resilience
from verrun.core import Blocked

REPLACED_POLICY = "f" * 64  # synthetic: the hash a new baseline would store
JAVA_11 = {**resilience.MAVEN_21, "gate": "MAVEN-JAVA-11", "jdk": "11.0.26"}
RED_RECORD = {"gate": "MAVEN-RED", "passed": True, "exit_code": 1, "tests": 14, "failures": 2, "errors": 0,
              "assertions": ["keeps a", "keeps b"]}


class EvidenceGates(resilience.GreenGates):
    """GREEN and RED that leave a synthetic log in their evidence folder and count their runs."""

    def red(self, task, workspace, evidence):
        self.calls.append("red")
        (evidence / "MAVEN-RED.stdout.log").write_text("marked failure evidence\n")
        return [dict(RED_RECORD)]

    def green(self, task, workspace, evidence, before, edited):
        (evidence / "MAVEN-JAVA-21.stdout.log").write_text("synthetic green log\n")
        return super().green(task, workspace, evidence, before, edited)


class EvidenceBindingTest(resilience.Fixture):
    def setUp(self):
        super().setUp()
        runs = [[dict(resilience.MAVEN_21), dict(resilience.CONSUMER_RUN), dict(JAVA_11)]]
        self.gates = self.base.gates = EvidenceGates(runs)
        with redirect_stdout(StringIO()):
            self.flow = self.base.approved_flow()
            self.flow.advance(stop="FINAL_REVIEW")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")
        self.assertIsInstance(self.flow.data.get("policy_hash"), str)
        self.assertIsNotNone(self.entry("green"), "setup: a GREEN checkpoint must be saved")
        self.assertIsNotNone(self.entry("red"), "setup: a RED checkpoint must be saved")
        self.assertTrue(self.entry("green")["evidence"], "setup: the GREEN checkpoint must name evidence files")
        self.assertTrue(self.entry("red")["evidence"], "setup: the RED checkpoint must name evidence files")

    def entry(self, stage):
        for checkpoint in self.flow.data.get("quality_checkpoints", {}).values():
            records = checkpoint.get("records") or []
            if records and str(records[0].get("evidence") or "").startswith(f"{stage}-evidence-"):
                return checkpoint
        return None

    def check_stage(self, stage):
        """quality_run of one stage: what it printed and how often the fake gate ran."""
        before = self.gates.calls.count(stage)
        with redirect_stdout(StringIO()) as out:
            self.flow.quality_run(stage)
        return out.getvalue(), self.gates.calls.count(stage) - before

    def tests_only(self):
        """The edits of the RED candidate: the task's tests without the production change."""
        tests = set(self.flow.task["test_files"])
        self.flow.data["edits"] = {path: text for path, text in self.flow.data["edits"].items() if path in tests}

    def green_history_only(self):
        self.flow.data["gates"] = [gate for gate in self.flow.data["gates"]
                                   if str(gate.get("evidence") or "").startswith("green-evidence-")]

    def test_identical_inputs_under_the_same_policy_reuse_the_evidence(self):
        reused = self.flow.data.get("reused", []).count("check:green")
        output, runs = self.check_stage("green")
        self.assertIn("[VERRUN] Reused GREEN evidence for identical candidate", output)
        self.assertEqual(runs, 0, "the same candidate under the same policy reuses its GREEN")
        self.assertEqual(self.flow.data["reused"].count("check:green"), reused + 1)

        self.green_history_only()
        self.assertIn("failing: keeps a, keeps b", self.flow.quality_summary(),
                      "the RED checkpoint of the same policy still explains the RED")

        self.tests_only()
        output, runs = self.check_stage("red")
        self.assertIn("[VERRUN] Reused RED evidence for identical candidate", output)
        self.assertEqual(runs, 0, "the same tests under the same policy reuse their RED")

    def test_altered_evidence_is_still_refused(self):
        for path in self.entry("green")["evidence"]:
            (self.flow.state.directory / path).write_text("altered\n")
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "Cached verification evidence differs"):
            self.flow.quality_run("green")

    def test_a_new_policy_runs_the_checks_again_and_the_summary_refuses_old_evidence(self):
        self.flow.data["policy_hash"] = REPLACED_POLICY
        self.flow.data["gates"] = []
        with self.assertRaisesRegex(Blocked, "needs the GREEN evidence",
                                    msg="[F030 regression] a checkpoint of another policy must not supply GREEN"):
            self.flow.quality_summary()

        output, runs = self.check_stage("green")
        self.assertEqual(runs, 1, "[F030 regression] GREEN must run again under a new policy")
        self.assertNotIn("Reused GREEN", output, "[F030 regression] GREEN evidence of another policy was reused")

        self.tests_only()
        output, runs = self.check_stage("red")
        self.assertEqual(runs, 1, "[F030 regression] RED must run again under a new policy")
        self.assertNotIn("Reused RED", output, "[F030 regression] RED evidence of another policy was reused")

    def test_the_summary_takes_no_red_from_a_checkpoint_of_another_policy(self):
        self.green_history_only()
        self.flow.data["policy_hash"] = REPLACED_POLICY
        summary = self.flow.quality_summary()
        self.assertNotIn("failing: keeps a, keeps b", summary,
                         "[F030 regression] RED of another policy must not explain the RED")
        self.assertIn("RED: no approved result from before the fix is recorded.", summary,
                      "[F030 regression] without RED of the current policy the summary must say so")

    def test_a_checkpoint_without_a_policy_hash_is_never_reused(self):
        for checkpoint in self.flow.data["quality_checkpoints"].values():
            checkpoint.pop("policy_hash", None)
        self.flow.data["gates"] = []
        with self.assertRaisesRegex(Blocked, "needs the GREEN evidence",
                                    msg="[F030 regression] a checkpoint of an older engine must not supply GREEN"):
            self.flow.quality_summary()

        output, runs = self.check_stage("green")
        self.assertEqual(runs, 1, "[F030 regression] GREEN must run again for a checkpoint without a policy hash")
        self.assertNotIn("Reused GREEN", output, "[F030 regression] a checkpoint without a policy hash was reused")

    def test_new_checkpoints_carry_the_policy_they_were_made_under(self):
        checkpoints = self.flow.data["quality_checkpoints"]
        self.assertTrue(checkpoints)
        for checkpoint in checkpoints.values():
            self.assertEqual(checkpoint.get("policy_hash"), self.flow.data["policy_hash"],
                             "[F030 regression] a saved checkpoint must store the approved policy hash")


if __name__ == "__main__":
    unittest.main()
