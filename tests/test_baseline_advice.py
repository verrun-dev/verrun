"""What changed since the approved baseline, and the advice that follows from it.

views.baseline_changes compares today's source, specification and rules with what the approval recorded and
names one action: refine, approve_baseline or inspect. views.following gives the matching next step on drift.
Everything is synthetic: a flow built by hand, a specification in a temporary folder and a patched
views.identity. No repository, Git, provider or model is used.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views
from verrun.cli import cli
from verrun.core import Blocked, sha

SPEC = b"# F001\nAdd a greeting.\n"
SECRET = "/private/secret-path: fatal: bad object 0123abcd"
APPROVE = f"{cli()} approve F001 --baseline"


def entry(text):
    return {"kind": "F", "sha256": sha(text.encode())}


def source(commit="c" * 40, **changed):
    """An identity as core.identity returns it. changed: file name to new content, replacing or adding."""
    files = {"src/a.py": "a", "src/b.py": "b", "src/other.py": "other", "tests/test_a.py": "test a"}
    files.update(changed)
    manifest = {name: entry(text) for name, text in files.items()}
    return {"commit": commit, "fingerprint": sha(json.dumps(manifest, sort_keys=True).encode()),
            "untracked": [], "manifest": manifest}


class Flow:
    """The parts of a task the views read. refinement_current follows Rules.refinement_current."""

    def __init__(self, folder, *, refinement=True, stage="REFINED"):
        self.root = Path(folder)
        self.cfg = {}
        self.task = {"id": "F001"}
        self.spec_path = self.root / "F001.md"
        self.spec_path.write_bytes(SPEC)
        self.policy = "policy-1"
        self.problem = None
        self.data = {"stage": stage, "stale": True, "events": [], "approvals": {"baseline": {"at": "x"}},
                     "baseline": source(), "task_hash": sha(SPEC), "policy_hash": "policy-1"}
        if refinement:
            self.data["refinement"] = {"outcome": "ready", "paths": ["src/a.py", "src/b.py"],
                                       "implementation_files": ["src/a.py", "src/new.py"],
                                       "test_files": ["tests/test_a.py"]}

    def policy_hash(self):
        return self.policy

    def refinement_current(self, replacement, task_hash):
        detail = self.data.get("refinement")
        if not detail:
            return False
        paths = set(detail["paths"] + detail["test_files"] + detail["implementation_files"])
        before = self.data["baseline"]["manifest"]
        return task_hash == self.data["task_hash"] and all(
            before.get(path) == replacement["manifest"].get(path) for path in paths)

    def scope_problem(self):
        return self.problem


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.flow = Flow(self.folder)

    def now(self, current=None, error=None):
        """Patch views.identity to return this source, or to fail."""
        patcher = patch.object(views, "identity", side_effect=error,
                               return_value=current if current is not None else source())
        patcher.start()
        self.addCleanup(patcher.stop)


class BaselineChanges(Case):
    def changes(self, current=None):
        self.now(current)
        result = views.baseline_changes(self.flow)
        self.assertIsInstance(result, dict)
        return result

    def test_nothing_changed(self):
        result = self.changes()
        self.assertIs(result["source_changed"], False)
        self.assertIs(result["specification_changed"], False)
        self.assertIs(result["policy_changed"], False)
        self.assertEqual(result["affected_files"], 0)
        self.assertEqual(result["action"], "approve_baseline")

    def test_source_change_outside_the_scope_keeps_the_refinement(self):
        result = self.changes(source(**{"src/other.py": "other, edited", "src/extra.py": "new"}))
        self.assertIs(result["source_changed"], True)
        self.assertIs(result["specification_changed"], False)
        self.assertIs(result["policy_changed"], False)
        self.assertEqual(result["affected_files"], 0)
        self.assertEqual(result["action"], "approve_baseline")

    def test_a_moved_commit_alone_is_a_source_change(self):
        result = self.changes(source(commit="d" * 40))
        self.assertIs(result["source_changed"], True)
        self.assertEqual(result["affected_files"], 0)
        self.assertEqual(result["action"], "approve_baseline")

    def test_changed_scope_files_are_counted_once_and_need_a_refinement(self):
        # src/a.py is both read and planned: one file. src/other.py is outside the scope. src/new.py is in
        # the scope but absent before and now: unchanged.
        current = source(**{"src/a.py": "a, edited", "tests/test_a.py": "edited", "src/other.py": "edited"})
        result = self.changes(current)
        self.assertIs(result["source_changed"], True)
        self.assertEqual(result["affected_files"], 2)
        self.assertEqual(result["action"], "refine")

    def test_a_planned_file_that_appeared_is_affected(self):
        result = self.changes(source(**{"src/new.py": "someone else wrote it"}))
        self.assertEqual(result["affected_files"], 1)
        self.assertEqual(result["action"], "refine")

    def test_a_scope_file_that_disappeared_is_affected(self):
        current = source()
        del current["manifest"]["src/b.py"]
        result = self.changes(current)
        self.assertEqual(result["affected_files"], 1)
        self.assertEqual(result["action"], "refine")

    def test_changed_specification_needs_a_refinement(self):
        self.flow.spec_path.write_bytes(SPEC + b"And a farewell.\n")
        result = self.changes()
        self.assertIs(result["specification_changed"], True)
        self.assertIs(result["source_changed"], False)
        self.assertIs(result["policy_changed"], False)
        self.assertEqual(result["affected_files"], 0)
        self.assertEqual(result["action"], "refine")

    def test_changed_policy_alone_keeps_the_refinement(self):
        self.flow.policy = "policy-2"
        result = self.changes()
        self.assertIs(result["policy_changed"], True)
        self.assertIs(result["source_changed"], False)
        self.assertIs(result["specification_changed"], False)
        self.assertEqual(result["action"], "approve_baseline")

    def test_a_scope_closed_by_the_rules_needs_a_refinement(self):
        self.flow.policy, self.flow.problem = "policy-2", "src/a.py is outside the allowed scope"
        result = self.changes()
        self.assertIs(result["policy_changed"], True)
        self.assertEqual(result["affected_files"], 0)
        self.assertEqual(result["action"], "refine")

    def test_without_a_refinement_no_files_are_counted(self):
        self.flow = Flow(self.folder, refinement=False)
        result = self.changes(source(**{"src/a.py": "a, edited"}))
        self.assertIsNone(result["affected_files"])
        self.assertIs(result["source_changed"], True)
        self.assertEqual(result["action"], "refine")

    def test_it_changes_nothing(self):
        before = json.dumps(self.flow.data, sort_keys=True)
        self.changes(source(**{"src/a.py": "a, edited"}))
        self.assertEqual(json.dumps(self.flow.data, sort_keys=True), before)
        self.assertEqual(self.flow.spec_path.read_bytes(), SPEC)

    def test_unreadable_source_asks_for_inspection_without_details(self):
        failures = [Blocked(SECRET), OSError(SECRET),
                    subprocess.CalledProcessError(128, ["git", "rev-parse", "HEAD"], stderr=SECRET.encode())]
        for error in failures:
            with self.subTest(error=type(error).__name__), patch.object(views, "identity", side_effect=error):
                result = views.baseline_changes(self.flow)
                self.assertEqual(result["action"], "inspect")
                self.assertNotIn("secret-path", repr(result))
                self.assertNotIn("bad object", repr(result))

    def test_unreadable_specification_asks_for_inspection_without_details(self):
        self.flow.spec_path.unlink()
        self.now()
        result = views.baseline_changes(self.flow)
        self.assertEqual(result["action"], "inspect")
        self.assertNotIn(str(self.flow.spec_path), repr(result))
        self.assertNotIn("No such file", repr(result))


class LiveStatus(Case):
    def status(self):
        flow = self.flow
        flow.pipeline = "standard"
        flow.cfg["pipelines"] = {"standard": {}}
        flow.planned = lambda: True
        flow.recheck_note = lambda: None
        with (patch.object(views, "live_flags", return_value=[]),
              patch.object(views, "task_title", return_value="Task"),
              patch.object(views, "roles_for", return_value=[]),
              patch.object(views, "models", return_value=[])):
            return views.status(flow, settled=True)

    def test_no_saved_refinement_is_not_an_approval_request(self):
        self.flow = Flow(self.folder, refinement=False, stage="REFINING")
        self.flow.data["approvals"] = {}
        self.now(source(commit="d" * 40))
        result = self.status()
        self.assertIsNone(result["needs_approval"])
        self.assertEqual(result["baseline_changes"]["action"], "refine")
        self.assertIn("No saved refinement", views.status_text(result))
        self.assertNotIn("after your approval", views.status_text(result))

    def test_unreadable_baseline_never_invites_approval_in_live_status(self):
        self.flow = Flow(self.folder, refinement=False)
        self.now(error=Blocked(SECRET))
        result = self.status()
        self.assertFalse(result["needs_approval"])
        self.assertEqual(result["baseline_changes"], {"action": "inspect"})
        self.assertNotIn(SECRET, views.status_text(result))


class Outlook(Case):
    """baseline_outlook answers as before."""

    def test_keep_refine_and_scope_problem(self):
        self.assertIsNot(views.KEEP, views.REFINE)
        self.now()
        self.assertIs(views.baseline_outlook(self.flow), views.KEEP)
        self.flow.problem = "src/a.py is outside the allowed scope"
        self.assertEqual(views.baseline_outlook(self.flow), self.flow.problem)

    def test_changed_scope_file_is_refine(self):
        self.now(source(**{"src/a.py": "a, edited"}))
        self.assertIs(views.baseline_outlook(self.flow), views.REFINE)

    def test_changed_specification_is_refine(self):
        self.flow.spec_path.write_bytes(b"another request\n")
        self.now()
        self.assertIs(views.baseline_outlook(self.flow), views.REFINE)

    def test_a_stale_marker_without_a_baseline_has_no_comparison(self):
        del self.flow.data["baseline"]
        with patch.object(views, "identity") as identity:
            self.assertIsNone(views.baseline_changes(self.flow))
            self.assertEqual(views.following(self.flow, None)["commands"], [APPROVE])
            identity.assert_not_called()

    def test_unreadable_source_stays_keep(self):
        self.now(error=Blocked(SECRET))
        self.assertIs(views.baseline_outlook(self.flow), views.KEEP)


class Following(Case):
    def step(self, attention=None):
        step = views.following(self.flow, attention)
        self.assertIsInstance(step["text"], str)
        self.assertTrue(step["commands"])
        return step

    def test_drift_with_a_kept_refinement_offers_the_new_baseline(self):
        self.now(source(**{"src/other.py": "edited"}))
        commands = self.step()["commands"]
        self.assertIn(APPROVE, commands)
        self.assertFalse([line for line in commands if " refine " in line])

    def test_drift_named_by_attention_offers_the_new_baseline(self):
        self.flow.data["stale"] = False
        self.now(source(**{"src/other.py": "edited"}))
        self.assertIn(APPROVE, self.step("The source drifted since the approval")["commands"])

    def test_drift_in_the_scope_offers_refine_not_approval(self):
        self.now(source(**{"src/a.py": "a, edited"}))
        commands = self.step()["commands"]
        self.assertTrue(any(line.startswith(f"{cli()} refine F001") for line in commands), commands)
        self.assertFalse([line for line in commands if " approve " in line])

    def test_drift_with_a_closed_scope_offers_refine_not_approval(self):
        self.flow.problem = "src/a.py is outside the allowed scope"
        self.now()
        commands = self.step()["commands"]
        self.assertTrue(any(line.startswith(f"{cli()} refine F001") for line in commands), commands)
        self.assertFalse([line for line in commands if " approve " in line])

    def assert_only_status(self, step):
        for line in step["commands"]:
            self.assertTrue(line.startswith(f"{cli()} status F001"), step["commands"])
        self.assertNotIn(APPROVE, step["text"])
        self.assertNotIn("secret-path", step["text"])
        self.assertNotIn("bad object", step["text"])

    def test_drift_with_unreadable_source_offers_only_status(self):
        for error in (Blocked(SECRET), OSError(SECRET)):
            with self.subTest(error=type(error).__name__), patch.object(views, "identity", side_effect=error):
                self.assert_only_status(self.step())

    def test_drift_with_unreadable_specification_offers_only_status(self):
        self.flow.spec_path.unlink()
        self.now()
        step = self.step()
        self.assert_only_status(step)
        self.assertNotIn(str(self.flow.spec_path), step["text"])

    def test_without_drift_the_earlier_advice_stands(self):
        self.now(error=AssertionError("the source is not read without drift"))
        self.flow.data.update(stale=False, approvals={})
        commands = self.step()["commands"]
        self.assertEqual(commands, [f"{cli()} show F001", f"{cli()} approve F001"])
        self.flow.data["stage"] = "BACKLOG"
        self.assertEqual(self.step()["commands"], [f"{cli()} refine F001"])
        self.flow.data.update(stage="FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.step()["commands"], [f"{cli()} diff F001", f"{cli()} approve F001"])
        self.assertEqual(self.step("Something else is wrong")["commands"], [f"{cli()} status F001"])

    def test_finished_by_hand_is_not_drift_advice(self):
        self.now(error=AssertionError("the source is not read for a finished task"))
        self.flow.data.update(stage="CANCELLED", delivered_by_hand={"at": "x"})
        self.assertEqual(self.step()["commands"], [f"{cli()} report F001"])


if __name__ == "__main__":
    unittest.main()
