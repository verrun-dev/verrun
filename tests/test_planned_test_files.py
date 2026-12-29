"""A sibling test cannot stand in for a file the approved plan promises to create."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun.core import Blocked, State, load_config, read_manifest
from verrun.workflow import Workflow

SIBLING = "tests/test_units.py"
PROMISED = "tests/test_order_flow.py"
OPTIONAL = "tests/test_optional.py"
SOURCE = "src/storage.py"
TEST = "def test_units():\n    assert True\n"


class PlannedTestFiles(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "tests").mkdir()
        (root / SIBLING).write_text("# Existing tests\n")
        task = dict(id="F001", kind="feature", directory="task")
        cfg = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        state = State(root / "state", task)
        fingerprint, manifest = read_manifest(root, [SIBLING, PROMISED, OPTIONAL, SOURCE])
        state.data.update(
            stage="TEST_IMPLEMENTATION", pipeline="standard",
            baseline=dict(fingerprint=fingerprint, manifest=manifest, commit="base"),
            refinement=dict(test_files=[SIBLING, PROMISED, OPTIONAL], implementation_files=[SOURCE],
                            risk="low", verification="green", outcome="ready"))
        self.flow = flow = Workflow(root, cfg, task, state, providers=None, quality=None)
        flow.data["plan"] = flow.artifact("plan.md", "Store orders and check the order flow")
        flow.data["plan_files"] = dict(plan_sha256=flow.data["plan"]["sha256"], files=[
            dict(path=SIBLING, change="add_tests"), dict(path=PROMISED, change="create"),
            dict(path=SOURCE, change="create")])
        flow.current_reviews = Mock(return_value={"tester": {"artifact": flow.artifact("tests.md", "Check both")}})
        flow.plan_notes = Mock(return_value={})
        flow.invoke = Mock(side_effect=[
            dict(changes=[dict(path=SIBLING, content="# Existing tests\n" + TEST)]),
            dict(changes=[dict(path=PROMISED, content=TEST)]),
            dict(changes=[dict(path=SOURCE, content="stored = True\n")])])
        flow.quality_run = Mock(return_value=[dict(gate="GREEN", passed=True, tests=2)])

    def test_return_to_writer_with_the_missing_path_and_keep_other_additions(self):
        flow = self.flow
        flow.implement("TEST_IMPLEMENTATION")
        self.assertEqual(flow.data["stage"], "TEST_IMPLEMENTATION")
        self.assertEqual(flow.data["red_corrections"], 1)
        self.assertIn(PROMISED, flow.data["red_feedback"])
        self.assertNotIn(OPTIONAL, flow.data["red_feedback"])
        self.assertNotIn(SOURCE, flow.data["red_feedback"])
        flow.implement("TEST_IMPLEMENTATION")
        self.assertIn(PROMISED, str(flow.invoke.call_args.args[3]))
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        self.assertEqual(set(flow.data["edits"]), {SIBLING, PROMISED})
        flow.implement("IMPLEMENTATION")
        flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")

    def test_no_extra_retry_after_test_correction_budget(self):
        flow = self.flow
        flow.data["red_corrections"] = flow.cfg["verrun"]["max_correction_iterations"]
        with self.assertRaisesRegex(Blocked, PROMISED) as caught:
            flow.implement("TEST_IMPLEMENTATION")
        self.assertEqual(caught.exception.code, "red_limit")
        flow.invoke.assert_called_once()

    def test_resume_cannot_accept_sibling_alone_before_a_fresh_or_cached_green(self):
        flow = self.flow
        flow.data["edits"] = {SIBLING: "# Existing tests\n" + TEST, SOURCE: "stored = True\n"}
        flow.data["stage"] = "GREEN_VERIFICATION"
        with self.assertRaisesRegex(Blocked, PROMISED):
            flow.implement("GREEN_VERIFICATION")
        flow.quality_run.assert_not_called()

    def test_final_approval_rechecks_a_previously_accepted_candidate(self):
        flow = self.flow
        flow.data["edits"] = {SIBLING: "# Existing tests\n" + TEST, SOURCE: "stored = True\n"}
        flow.data.update(stage="FINAL_APPROVAL_REQUIRED", verified_candidate=flow.candidate_hash(),
                         final_review=dict(artifact=flow.artifact("review.md", "OK"), verdict="APPROVED",
                                           binding=flow.binding(diff=True)),
                         exported_diff=flow.artifact("candidate.diff", flow.diff_text()))
        flow.has_approval = Mock(return_value=True)
        confirm = Mock(return_value=True)
        with self.assertRaisesRegex(Blocked, PROMISED):
            flow.approve("final", confirm)
        confirm.assert_not_called()

    def test_permission_alone_or_a_prior_plan_does_not_require_a_file(self):
        flow = self.flow
        flow.data["plan_files"]["plan_sha256"] = "stale"
        flow.implement("TEST_IMPLEMENTATION")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        flow.require_approved_test_lines()
