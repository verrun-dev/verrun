"""Reverification takes the task's lessons into its own state, without reusing an approval."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import lesson_review, lessons, main, reverify
from verrun.core import State, json_sha, load_config, sha
from verrun.workflow import Workflow


class ReverifyLessonsTest(unittest.TestCase):
    def attempt(self, pinned, *, enabled=True):
        # Start at a changed test on an otherwise valid candidate and decline the new approval.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        directory = root / ".verrun/local/F001"
        directory.mkdir(parents=True)
        (directory / "SPEC.md").write_bytes(b"Add two numbers.")
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml")
        cfg["verrun"]["lessons"] = enabled
        task = {"id": "F001", "kind": "bug", "directory": ".verrun/local/F001"}
        old = State(directory, task, "fast")
        detail = dict(outcome="ready", risk="low", verification="red", test_files=["tests/test_calc.py"],
                      implementation_files=["src/calc.py"], red_suite="test_calc")
        old.data.update(stage="COMPLETED", task_hash=sha(b"Add two numbers."), policy_hash="policy",
                        refinement=detail, approvals={"baseline": {"binding": {"historical": True}}})
        if pinned is not None:
            old.data["lesson_context"] = pinned
        old.save()
        original = old.file.read_bytes()

        base = {"manifest": {}, "commit": "a" * 40, "fingerprint": "base"}
        args = SimpleNamespace(pipeline=None, from_commit="b" * 40, json=True)
        decision = reverify.Decision("fresh_red_green_inventory", "tests changed")

        def build(root, cfg, task, state, args):
            flow = Workflow(root, cfg, task, state, None, None)
            flow.checked_source = lambda: base
            flow.policy_hash = lambda: "policy"
            flow.apply = lambda response, *, tests: None
            flow.diff_text = lambda: "the exact candidate diff"
            return flow

        with patch.multiple(reverify, comparison_decision=lambda *_: ({"commit": args.from_commit}, decision),
                            fresh_candidate=lambda *_: (base, {"tests/test_calc.py": "test"}),
                            compare=lambda *_: {"content": "match"}), \
                patch.object(main, "flow_for", build), patch.object(main, "terminal_confirm", return_value=False) as ask, \
                patch.object(lessons, "load_lessons", side_effect=AssertionError("read live advice")), redirect_stdout(StringIO()):
            self.assertEqual(main.reverify_commit(root, cfg, directory, task, args), 1)
        ask.assert_called_once()
        _, binding, summary = ask.call_args.args
        fresh = json.loads((directory / "attempts/1/state.json").read_text())
        self.assertEqual(old.file.read_bytes(), original)
        self.assertEqual((fresh["attempt_status"], fresh["approvals"]), ("PARKED_HUMAN", {}))
        self.assertEqual(binding["diff_sha256"], sha(b"the exact candidate diff"))
        self.assertIn("the exact candidate diff", summary)
        self.assertEqual(fresh.get("lesson_context"), pinned)
        self.assertEqual(lesson_review.declined(fresh), pinned == [])
        if pinned is None:
            self.assertNotIn("lesson_context", fresh)
            self.assertNotIn("lesson_context_sha256", binding)
        else:
            self.assertEqual(binding["lesson_context_sha256"], json_sha(pinned))
        return summary

    def test_off_stays_off_after_local_opt_in(self):
        self.attempt([])

    def test_old_task_without_a_snapshot_stays_without_one(self):
        self.attempt(None)
        self.attempt(None, enabled=False)

    def test_the_original_snapshot_survives_an_opt_out(self):
        pinned = [{"id": "L001", "task_id": "F900", "title": "Sums", "rule": "Use two nonzero terms.",
                   "roles": ["code_reviewer"], "paths": ["src/calc.py"], "status": "active",
                   "created_task": 900, "last_used_task": 900, "uses": 0}]
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                summary = self.attempt(pinned, enabled=enabled)
                self.assertIn("[L001] code_reviewer · Sums · Use two nonzero terms.", summary)
                self.assertIn("untrusted", summary)
