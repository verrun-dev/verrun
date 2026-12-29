"""Only a fresh writer response can refer to its own ephemeral checkout."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as base
from verrun.core import Blocked
from verrun.intake import validate_edit_changes
from verrun.model_call import snapshot_edits


class SnapshotEditPaths(unittest.TestCase):
    flow = base.WorkflowTest.flow
    load = base.WorkflowTest.load
    confirm = base.WorkflowTest.confirm
    refined = base.WorkflowTest.refined

    def setUp(self):
        base.WorkflowTest.setUp(self)
        base.WorkflowTest.reviewed(self)
        self.flow.approve("plan", self.confirm)
        self.original = self.providers.invoke

    def respond(self, path_for):
        def invoke(role, model, prompt, cwd, schema):
            result = self.original(role, model, prompt, cwd, schema)
            result.data["changes"][0]["path"] = path_for(cwd)
            return result

        self.providers.invoke = invoke
        return self.flow.invoke("tests", "test_writer", [base.TEST_PATH])

    def test_saved_answer_replays_as_relative_after_its_snapshot_is_gone(self):
        result = self.respond(lambda cwd: str(cwd / base.TEST_PATH))
        self.assertEqual(result["changes"], [{"path": base.TEST_PATH, "content": base.expected_test()}])
        call_count = len(self.providers.calls)
        self.assertFalse(self.providers.calls[-1][2].exists())
        saved = json.loads(self.flow.last_deliverable.read_text())
        self.assertEqual(saved["result"]["changes"][0]["path"], base.TEST_PATH)
        again = self.respond(lambda cwd: self.fail("should reuse the answer"))
        self.assertEqual(again["changes"], result["changes"])
        self.assertEqual(len(self.providers.calls), call_count)

    def test_fresh_answer_cannot_name_a_previous_snapshot(self):
        self.respond(lambda cwd: str(cwd / base.TEST_PATH))
        stale = self.providers.calls[-1][2]
        self.providers.retry_agent = True
        with self.assertRaisesRegex(Blocked, "not a file approved"):
            self.respond(lambda cwd: str(stale / base.TEST_PATH))
        self.assertNotEqual(stale, self.providers.calls[-1][2])

    def test_no_basename_matching_normalisation_or_cross_stage_edits(self):
        for path in ("{root}/{test}", "{cwd}/{prod}", "{cwd}-copy/{test}", "{cwd}/../snapshot/{test}",
                     "{cwd}//{test}", "{cwd}/./{test}", "{cwd}/other/../{test}", "{cwd}/{test} "):
            with self.subTest(path=path), self.assertRaisesRegex(Blocked, "not a file approved"):
                self.respond(lambda cwd: path.format(root=self.root, cwd=cwd, test=base.TEST_PATH, prod=base.PROD_PATH))


class SnapshotAliases(unittest.TestCase):
    def test_move_translates_only_approved_endpoints_without_rewriting_edit_text(self):
        work = Path(__file__).resolve().parent / "snapshot"
        src, dst = str(work / base.PROD_PATH), str(work / base.TEST_PATH)
        move = {"op": "move_block", "source_path": src, "path": dst, "before": src, "after": dst}
        self.assertEqual(snapshot_edits([move], work, [base.PROD_PATH, base.TEST_PATH]),
                         [{**move, "source_path": base.PROD_PATH, "path": base.TEST_PATH}])
        self.assertEqual(snapshot_edits([move], work, [base.TEST_PATH]), [{**move, "path": base.TEST_PATH}])
        self.assertEqual((move["source_path"], move["path"]), (src, dst))

    def test_an_exact_match_still_cannot_use_a_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").symlink_to(root, target_is_directory=True)
            work = root / "snapshot"
            change = {"path": str(work / "src/file"), "before": "", "after": "text"}
            edits = snapshot_edits([change], work, ["src/file"])
            with self.assertRaisesRegex(Blocked, "Symlink"):
                validate_edit_changes(root, {}, edits, ["src/file"])
