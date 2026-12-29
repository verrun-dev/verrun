"""A passing test update and release note alone cannot deliver a planned code change."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun.core import Blocked, State, load_config, read_manifest
from verrun.workflow import Workflow


SOURCE, OTHER = "src/shipping.py", "src/delivery.py"
TEST, NOTES = "tests/test_shipping.py", "CHANGELOG.md"
OLD, NEW = "LIMIT = 500\n", "LIMIT = 600\n"
BEFORE, AFTER = "assert shipping(500) == 0", "assert shipping(600) == 0"


class ProductionDiffTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        files = {SOURCE: OLD, TEST: BEFORE + "\n", NOTES: "# Changes\n"}
        for name, text in files.items():
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text(text)
        task = dict(id="F001", kind="improvement", directory="task")
        cfg = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        state = State(root / "state", task)
        fingerprint, manifest = read_manifest(root, files)
        state.data.update(
            stage="GREEN_VERIFICATION", pipeline="standard",
            baseline=dict(fingerprint=fingerprint, manifest=manifest, commit="base"),
            refinement=dict(test_files=[TEST], implementation_files=[SOURCE, OTHER, NOTES],
                            risk="low", verification="green", outcome="ready",
                            test_updates=[dict(path=TEST, before=BEFORE, after=AFTER, phase="before_green",
                                               reason="Free shipping from 600")]),
            edits={NOTES: "# Changes\n- Free shipping from 600.\n"})
        self.flow = flow = Workflow(root, cfg, task, state, providers=None, quality=None)
        flow.data["plan"] = flow.artifact("plan.md", "Free shipping from 600")
        self.plan(SOURCE)
        flow.use_test_updates()
        flow.quality_run = Mock(return_value=[dict(gate="GREEN", passed=True, tests=1)])

    def plan(self, *sources):
        files = [dict(path=TEST, change="change_tests"), dict(path=NOTES, change="modify")]
        files.extend(dict(path=name, change="create" if name == OTHER else "modify") for name in sources)
        self.flow.data["plan_files"] = dict(plan_sha256=self.flow.data["plan"]["sha256"], files=files)

    def test_test_update_and_changelog_return_to_developer_then_verify_the_fix(self):
        flow = self.flow
        flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        self.assertNotIn("verified_candidate", flow.data)
        flow.quality_run.assert_not_called()
        self.assertIn(SOURCE, flow.data["correction_reason"])
        self.assertEqual(flow.data["edits"][TEST], AFTER + "\n")
        flow.invoke = Mock(return_value=dict(changes=[dict(path=SOURCE, content=NEW)]))
        flow.implement("IMPLEMENTATION")
        self.assertEqual(flow.invoke.call_args.args[:2], ("correct", "developer"))
        self.assertEqual(flow.data["stage"], "GREEN_VERIFICATION")
        flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        flow.quality_run.assert_called_once_with("green")
        self.assertEqual(flow.data["verified_candidate"], flow.candidate_hash())
        self.assertEqual(flow.data["corrections"], 1)

    def test_reverting_to_baseline_and_changing_an_unplanned_file_does_not_count(self):
        flow = self.flow
        flow.data["edits"][SOURCE] = NEW
        flow.apply(dict(changes=[dict(path=SOURCE, content=OLD), dict(path=OTHER, content=NEW)]), tests=False)
        flow.data["corrections"] = flow.cfg["verrun"]["max_correction_iterations"]
        with self.assertRaisesRegex(Blocked, "Correction limit"):
            flow.implement("GREEN_VERIFICATION")
        self.assertNotIn("verified_candidate", flow.data)

    def test_a_correction_can_keep_the_previous_production_edit(self):
        flow = self.flow
        flow.data["edits"][SOURCE] = NEW
        flow.apply(dict(changes=[dict(path=NOTES, content="# Changes\n- Corrected note.\n")]), tests=False)
        flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")

    def test_one_planned_source_is_enough_even_when_it_is_new(self):
        self.plan(SOURCE, OTHER)
        self.flow.data["edits"][OTHER] = NEW
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")

    def test_permission_to_write_code_alone_does_not_require_a_code_change(self):
        self.plan()
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")

    def test_no_declaration_does_not_turn_the_scope_into_a_plan(self):
        self.flow.data.pop("plan_files")
        self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")

    def test_docs_only_under_a_source_directory(self):
        flow = self.flow
        path = "src/verrun/prompts/plan.txt"
        flow.task.update(kind="docs", test_files=[], test_updates=[], implementation_files=[path])
        flow.data["edits"] = {path: "New wording."}
        flow.data["plan_files"]["files"] = [dict(path=path, change="create")]
        flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")

    def test_preserve_with_a_source_edit_still_checks_the_inventory(self):
        flow = self.flow
        flow.task.update(kind="refactor", verification="preserve", test_files=[], test_updates=[])
        flow.data["plan_files"]["files"] = [dict(path=SOURCE, change="modify")]
        flow.data["edits"] = {SOURCE: "LIMIT = (500)\n"}
        flow.require_preserved_tests = Mock()
        flow.implement("GREEN_VERIFICATION")
        flow.require_preserved_tests.assert_called_once()
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
