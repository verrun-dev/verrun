"""Final approval rechecks the recorded GREEN without starting another build or a runtime probe."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import checkpoints
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.policy.candidate import OWNER
from verrun.quality import Quality
from verrun.workflow import Workflow


class FinalGreen(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cfg = load_config(ROOT / "tests/fixtures/python-project/.verrun/verrun.toml", include_local=False)
        task = dict(id="F001", kind="docs", title="Guide", directory="task")
        state = State(root / "state", task, "fast")
        (root / "README.md").write_text("Before\n")
        fingerprint, manifest = read_manifest(root, ["README.md"])
        base = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        flow = self.flow = Workflow(root, cfg, task, state, None, Quality(cfg, root / "cache"))
        state.data.update(stage="REFINED", refinement=dict(
            outcome="ready", risk="low", pipeline="fast", verification="green", title="Guide",
            paths=[], test_files=[], implementation_files=["README.md"], findings=[]))
        flow.configure_scope(state.data["refinement"])
        (root / "task").mkdir()
        flow.spec_path.write_text("Document the calculator.\n")
        self.enterContext(patch("verrun.rules.identity", return_value=base))
        self.enterContext(patch.object(Quality, "process", side_effect=AssertionError("unexpected build")))
        self.enterContext(patch.object(Quality, "runtime_identity", side_effect=AssertionError("unexpected probe")))
        flow.policy_hash = Mock(return_value="b" * 64)
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        data = flow.data
        data["edits"] = {"README.md": "After\n"}
        candidate = flow.candidate_hash()
        folder = state.directory / "green-evidence-1"
        folder.mkdir()
        self.log = folder / "UNITTEST.stdout.log"
        self.log.write_text("two passed\n")
        records = [dict(gate="DIFF-1", passed=True),
                   dict(gate="UNITTEST", tests=2, passed=True, reports={"tests": {"tests": 2}}, command=["python3"])]
        for record in records:
            record.update(candidate=candidate, evidence=folder.name)
        key = checkpoints.key("green", base["commit"], candidate, cfg["quality"], ["original"], data["policy_hash"])
        self.checkpoint = dict(policy_hash=data["policy_hash"], baseline_commit=base["commit"],
                               records=records, evidence=checkpoints.evidence_manifest(state.directory, folder))
        data.update(stage="FINAL_APPROVAL_REQUIRED", verified_candidate=candidate,
                    gates=deepcopy(records), quality_checkpoints={key: self.checkpoint},
                    final_review=dict(artifact=flow.artifact("review.md", "OK"), verdict="APPROVED",
                                      binding=flow.binding(diff=True)),
                    exported_diff=flow.artifact("candidate.diff", flow.diff_text()))
        flow.state.save()

    def refused(self):
        flow = self.flow
        for actor in (OWNER, "verrun run F001 --auto"):
            with self.subTest(actor=actor), patch.object(flow, "auto", actor != OWNER):
                ask = Mock(return_value=True)
                with self.assertRaises(Blocked):
                    flow.approve("final", ask, actor=actor)
                ask.assert_not_called()
                self.assertNotIn("final", flow.data["approvals"])
                self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")

    def test_complete_evidence_is_accepted_without_reprobing_a_different_executor(self):
        self.assertTrue(self.flow.approve("final", lambda *_: True))

    def test_reused_checkpoint_with_no_live_gate_is_still_valid(self):
        self.flow.data["gates"] = []
        self.assertTrue(self.flow.approve("final", lambda *_: True, actor="verrun run F001 --auto"))

    def test_no_green_in_either_place(self):
        self.flow.data.update(gates=[], quality_checkpoints={})
        self.refused()

    def test_failed_live_gate_cannot_hide_behind_a_passing_checkpoint(self):
        self.flow.data["gates"][-1]["passed"] = False
        self.refused()

    def test_another_candidate_in_the_live_batch_contradicts_its_checkpoint(self):
        self.flow.data["gates"][-1]["candidate"] = "another"
        self.refused()

    def test_another_policy_cannot_supply_the_only_checkpoint(self):
        self.flow.data["gates"] = []
        self.checkpoint["policy_hash"] = "other"
        self.refused()

    def test_same_candidate_needs_all_required_checks_in_one_batch(self):
        self.checkpoint["records"].pop()
        self.flow.data["gates"] = deepcopy(self.checkpoint["records"])
        self.refused()

    def test_a_skipped_test_cannot_pass_on_the_boolean_alone(self):
        self.checkpoint["records"][-1]["skipped"] = 1
        self.flow.data["gates"][-1]["skipped"] = 1
        self.refused()

    def test_a_removed_log_invalidates_the_reviewed_evidence(self):
        self.log.unlink()
        self.refused()

    def test_two_partial_runs_never_count_as_one(self):
        self.checkpoint["records"][-1]["evidence"] = "green-evidence-2"
        self.flow.data["gates"] = deepcopy(self.checkpoint["records"])
        self.refused()

    def test_the_previous_success_cannot_mask_a_later_failed_green(self):
        latest = dict(self.checkpoint["records"][-1], evidence="green-evidence-2", passed=False)
        self.flow.data["gates"].append(latest)
        self.refused()

    def test_another_candidate_is_not_evidence_even_if_the_checkpoint_agrees(self):
        for record in self.checkpoint["records"]:
            record["candidate"] = "other"
        self.flow.data["gates"] = deepcopy(self.checkpoint["records"])
        self.refused()

    def test_a_live_gate_alone_is_not_a_verified_checkpoint(self):
        self.flow.data["quality_checkpoints"] = {}
        self.refused()

    def test_missing_evidence_fields_do_not_crash_approval(self):
        self.checkpoint.pop("records")
        self.refused()

    def test_a_configured_command_without_xml_does_not_need_test_counts(self):
        self.flow.cfg["quality"]["checks"][0].pop("reports")
        check = self.checkpoint["records"][-1]
        check.pop("tests")
        check.update(reports={}, exit_code=0)
        self.flow.data["gates"] = deepcopy(self.checkpoint["records"])
        self.assertTrue(self.flow.approve("final", lambda *_: True))

    def test_another_parent_cannot_supply_the_checkpoint(self):
        self.checkpoint["baseline_commit"] = "other"
        self.refused()

    def test_no_gate_name_is_a_stop(self):
        self.checkpoint["records"][-1].pop("gate")
        self.flow.data["gates"] = deepcopy(self.checkpoint["records"])
        self.refused()

    def test_optional_jdk_is_allowed_only_in_the_live_review(self):
        options = self.flow.cfg["quality"]
        options["require_all_java_versions"] = False
        options["checks"].append(dict(name="JAVA-11", java=11, argv=["java", "-version"]))
        record = dict(self.checkpoint["records"][0], gate="JAVA-11", missing=True, reason="Java 11 unavailable")
        self.checkpoint["records"].append(record)
        self.flow.data["gates"] = []
        self.refused()
        self.flow.data["gates"] = deepcopy(self.checkpoint["records"])
        self.assertTrue(self.flow.approve("final", lambda *_: True))

    def test_evidence_lost_while_the_owner_decides_is_not_approved(self):
        def confirm(*_):
            self.log.unlink()
            return True
        with self.assertRaises(Blocked):
            self.flow.approve("final", confirm)
        self.assertNotIn("final", self.flow.data["approvals"])
