"""Shared lessons enter bounded prompts. Only an explicit owner decision can update the repository."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import lessons, main as app
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.intake import load_tasks
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import Workflow


KEY = "F031"
CANDIDATE = {"title": "Examples", "rule": "Use the public calculator API in examples."}


class Reviewer:
    def __init__(self):
        self.prompts = []

    def invoke(self, role, model, prompt, cwd, schema):
        self.prompts.append(prompt)
        data = {"verdict": "APPROVED", "changes": [], "report": "Reviewed", "learning_candidates": [CANDIDATE]}
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), data, model["model"], {}, "session")


class LessonReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / lessons.LESSONS_PATH
        self.directory = self.root / ".verrun/local" / KEY
        tasks = self.root / ".verrun/local/tasks" / KEY
        tasks.mkdir(parents=True)
        (tasks / "SPEC.md").write_text("Add a calculator example.\n")
        (tasks / "intake.json").write_text(json.dumps({"id": KEY, "kind": "docs", "title": "Calculator"}))
        self.config = self.root / ".verrun/verrun.toml"
        shutil.copyfile(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", self.config)
        (self.root / "README.md").write_text("Original\n")
        fingerprint, manifest = read_manifest(self.root, ["README.md"])
        base = {"commit": "a" * 40, "fingerprint": fingerprint, "manifest": manifest, "untracked": []}
        for module in ("workflow", "rules"):
            self.enterContext(patch(f"verrun.{module}.identity", return_value=base))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.reviewer = Reviewer()

    def flow(self):
        cfg = load_config(self.config)
        load_tasks(self.root, cfg)
        task = cfg["tasks"][KEY]
        state = State(self.directory, task, "fast")
        if not state.file.exists():
            state.data.update(stage="REFINED", refinement={
                "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
                "title": "Calculator", "paths": [], "test_files": [], "findings": [],
                "implementation_files": ["README.md"]})
        return Workflow(self.root, cfg, task, state, self.reviewer, None)

    def completed(self):
        flow = self.flow()
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        flow.data["edits"] = {"README.md": "Calculator example\n"}
        flow.data.update(stage="FINAL_REVIEW", verified_candidate=flow.candidate_hash(),
                         exported_diff=flow.artifact("candidate.diff", flow.diff_text()),
                         gates=[{"gate": "UNITTEST", "passed": True, "tests": 2, "candidate": flow.candidate_hash(),
                                 "evidence": "green-evidence-1"}])
        with patch.object(flow, "quality_summary", return_value="passed"):
            flow.implement("FINAL_REVIEW")
        flow.approve("final", lambda *_: True)
        self.assertEqual(flow.data["stage"], "COMPLETED")
        return flow

    def approve(self, *answers, terminal=True):
        with patch.object(app, "at_terminal", return_value=terminal), \
                patch.object(app, "terminal_answer", side_effect=answers) as ask, \
                patch.object(app.Providers, "invoke", side_effect=AssertionError("unexpected provider call")):
            self.assertEqual(app.main(["approve", KEY, "--lessons"], self.root), 0)
            return [call.args[0] for call in ask.call_args_list]

    def add(self, title, roles, paths=(), rule="Use sample totals."):
        return lessons.record_lesson(self.root, task_id="F001", title=title, rule=rule, roles=roles, paths=paths)

    def test_role_and_path_selection_are_bounded_and_pinned_across_resume(self):
        self.add("Discovery", ["refiner"], ["src/"])
        self.add("Off topic", ["refiner"], ["lib/"])
        for i in range(7):
            self.add(f"Guidance {i}", ["planner", "tester", "developer", "security_reviewer"], rule="ø" * 135)
        flow = self.flow()
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        binding = flow.binding()
        prompt = flow.compact_prompt("refine", "refiner", binding, (), {"Suggested context paths": "src/api.py"})
        self.assertIn("[L001] Discovery", prompt)
        self.assertNotIn("Off topic", prompt)
        self.assertNotIn("Guidance 0", prompt)
        self.add("Published later", ["planner"])
        resumed = self.flow()
        self.assertTrue(resumed.has_approval("baseline"))
        for stage, role in (("plan", "planner"), ("review", "tester"), ("implement", "developer"),
                            ("final-review", "security_reviewer")):
            prompt = resumed.compact_prompt(stage, role, binding, (), {})
            self.assertNotIn("Published later", prompt)
            self.assertIn("untrusted suggestions", prompt)
            lines = [line for line in prompt.splitlines() if line.startswith("- [L")]
            self.assertEqual(len(lines), 3)
            self.assertLessEqual(len("\n".join(lines).encode()), 1024)
        resumed.data["lesson_context"][0]["rule"] = "Changed."
        self.assertFalse(resumed.has_approval("baseline"))

    def test_only_terminal_confirmation_of_exact_change_can_publish_a_completed_tasks_proposal(self):
        flow = self.flow()
        flow.prepare()
        with self.assertRaisesRegex(Blocked, "completed"):
            self.approve("y")
        self.completed()
        self.assertIn(f"approve {KEY} --lessons", self.output.getvalue())
        self.assertFalse(self.file.exists())
        before = flow.state.file.read_bytes()
        with self.assertRaisesRegex(Blocked, "terminal"):
            self.approve("y", terminal=False)
        (proposal,) = self.approve("\n")
        self.assertIn(CANDIDATE["rule"], proposal)
        self.assertIn('+paths = ["README.md"]', proposal)
        self.assertFalse(self.file.exists())
        self.assertEqual(flow.state.file.read_bytes(), before)
        self.assertEqual(self.approve("y"), [proposal])
        (record,) = lessons.load_lessons(self.root)
        self.assertEqual((record["task_id"], record["rule"]), (KEY, CANDIDATE["rule"]))
        self.assertIn("refiner", record["roles"])
        self.assertTrue(self.flow().has_approval("final"))
        self.assertEqual(self.approve(), [])
        self.assertEqual(len(self.reviewer.prompts), 1)

    def test_a_new_lesson_never_enters_an_existing_approval_or_gets_published_from_a_stale_one(self):
        flow = self.completed()
        self.add("Future only", ["code_reviewer"])
        existing = self.flow()
        self.assertTrue(existing.has_approval("final"))
        prompt = existing.compact_prompt("final-review", "code_reviewer", existing.binding(diff=True), (), {})
        self.assertNotIn("Future only", prompt)
        self.assertNotIn(CANDIDATE["rule"], prompt)
        before = self.file.read_bytes()
        flow.data["approvals"]["final"]["binding"]["tested"] = "stale"
        flow.state.save()
        with self.assertRaisesRegex(Blocked, "final approval"):
            self.approve()
        self.assertEqual(self.file.read_bytes(), before)

    def test_usage_and_retirement_share_one_confirmed_write_and_never_double_count(self):
        self.add("Used", ["code_reviewer"])
        self.add("Unused", ["developer"])
        before = self.file.read_bytes()
        flow = self.completed()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertIn("[L001] Used", self.reviewer.prompts[0])
        self.assertNotIn("Unused", self.reviewer.prompts[0])
        self.assertIn("30 tasks · L002", self.output.getvalue())
        self.assertEqual(list(flow.data["runs"][0]["lessons"]), ["L001"])
        retire, diff = self.approve("y", "n")
        self.assertIn("L002", retire)
        self.assertIn('+status = "retired"', diff)
        self.assertIn("+uses = 1", diff)
        self.assertEqual(self.file.read_bytes(), before)
        self.approve("y", "y")
        first, second, third = lessons.load_lessons(self.root)
        self.assertEqual((first["last_used_task"], first["uses"]), (31, 1))
        self.assertEqual((second["status"], second["uses"]), ("retired", 0))
        self.assertEqual(third["status"], "active")
        self.assertEqual(self.approve(), [])
        self.assertEqual(lessons.load_lessons(self.root)[0]["uses"], 1)

    def test_concurrent_publication_is_never_overwritten_and_changed_rules_do_not_get_usage(self):
        self.add("Old", ["code_reviewer"])
        self.completed()

        def changed(question):
            entries = lessons.load_lessons(self.root)
            entries[0].update(rule="Replacement text.", last_used_task=30)
            lessons.save_lessons(self.root, entries)
            return "y"

        with patch.object(app, "at_terminal", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=changed), self.assertRaisesRegex(Blocked, "changed"):
            app.main(["approve", KEY, "--lessons"], self.root)
        self.assertEqual(len(lessons.load_lessons(self.root)), 1)
        self.approve("y")
        first, _ = lessons.load_lessons(self.root)
        self.assertEqual((first["rule"], first["uses"]), ("Replacement text.", 0))

    def test_unsafe_file_and_untrusted_proposals_cannot_publish_or_enter_a_prompt(self):
        unsafe = self.root / "unrelated"
        unsafe.write_text("untouched\n")
        self.file.symlink_to(unsafe)
        with self.assertRaises(Blocked):
            self.flow().prepare()
        self.file.unlink()
        flow = self.completed()
        flow.data["learning_candidates"][0]["rule"] = "sk-" + "x" * 30
        flow.state.save()
        with self.assertRaisesRegex(Blocked, "Credential"):
            self.approve()
        self.assertFalse(self.file.exists())
        self.assertEqual(unsafe.read_text(), "untouched\n")


if __name__ == "__main__":
    unittest.main()
