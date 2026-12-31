"""A terminal may resume one known private checkpoint, never an unknown provider outcome."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_feature_delivery as fixture
import test_managed_feature as managed
from verrun import main as app, providers
from verrun.core import Blocked, State
from verrun.features import private, runner
from verrun.verification import isolated_java
from verrun.workflow import Workflow


class ManagedCheckpointTest(managed.Fixture):
    def setUp(self):
        super().setUp()
        managed.git(self.root, "config", "user.name", "Test")
        managed.git(self.root, "config", "user.email", "owner@example.invalid")
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(app, "IsolatedExecution", fixture.FakeSandbox))
        self.enterContext(patch.object(app, "unattended_execution_available", return_value=True))
        self.enterContext(patch.object(providers, "executable_for", side_effect=AssertionError("real provider")))
        self.enterContext(patch.object(providers.Providers, "ready", return_value="synthetic provider"))
        self.prompts, self.calls = [], []
        self.args = SimpleNamespace(feature_id=self.key, feature_name="Bedre saksoversikt", kind="feature")
        self.doc = {"version": 1, "requirements": ["R1", "R2"], "parts": [fixture.part(1), fixture.part(2)]}

    def ask(self, prompt):
        self.prompts.append(prompt)
        return "yes"

    def resume(self, ask=None):
        return runner.run(self.root, self.cfg, SimpleNamespace(resume=self.key), "feature --resume",
                          None, command=app.main, ask=ask or self.ask)

    def prepare_pause(self, stage="PAUSED", code="owner"):
        self.assertEqual(runner.run(self.root, self.cfg, self.args, "feature", self.doc,
                                    command=lambda *_a, **_kw: 2, ask=self.ask), 2)
        self.clone = private.location(self.root, self.key)
        batch = runner._integration(self.clone, private.restore(self.root, self.clone, self.cfg)["pin"])
        state = State(batch.local / "F001", batch.cfg["tasks"]["F001"])
        if stage is None:
            return state
        state.data["stage"] = "GREEN_VERIFICATION"
        state.move(stage, "Synthetic stop")
        state.data["events"][-1]["code"] = code
        state.save()
        return state

    def test_unfinished_provider_file_stops_before_confirmation_even_with_empty_history(self):
        state = self.prepare_pause()
        path = state.directory / "implement-developer-x/result.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"stage": "implement", "unfinished": True}))
        before = state.file.read_bytes()
        with self.assertRaisesRegex(Blocked, "unknown outcome") as stopped:
            self.resume()
        self.assertIn("resume F001 --subscription-only", str(stopped.exception))
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(state.file.read_bytes(), before)

    def test_unfinished_call_appearing_under_lock_stops_non_java_refinement(self):
        self.unfinished_at_lock(paused=False)

    def test_unfinished_call_under_lock_invalidates_confirmed_backlog_pause(self):
        self.unfinished_at_lock(paused=True)

    def unfinished_at_lock(self, *, paused):
        state = self.prepare_pause(None)
        self.assertEqual(state.data["stage"], "BACKLOG")
        if paused:
            state.move("PAUSED", "Interrupted before refinement")
            state.data["events"][-1]["code"] = "owner"
            state.save()
        original = State.lock
        path = state.directory / "refine-interrupted/result.json"

        @contextmanager
        def race(current):
            with original(current):
                if current.directory == state.directory and not path.exists():
                    path.parent.mkdir()
                    path.write_text(json.dumps({"stage": "refine", "unfinished": True}))
                yield

        with patch.object(State, "lock", race), patch.object(Workflow, "refine") as refine:
            if paused:
                with self.assertRaisesRegex(Blocked, "changed during startup"):
                    self.resume()
                self.assertEqual(json.loads(state.file.read_text())["stage"], "PAUSED")
            else:
                self.assertEqual(self.resume(), app.STOPPED, self.out.getvalue())
                self.assertIn("unknown outcome", self.out.getvalue())
        self.assertTrue(path.exists())
        refine.assert_not_called()

    def test_not_even_owner_pause_can_hide_a_previous_block(self):
        state = self.prepare_pause("BLOCKED", "call_limit")
        state.move("PAUSED", "Requested from terminal")
        state.data["events"][-1]["code"] = "owner"
        state.save()
        with self.assertRaisesRegex(Blocked, "F001"):
            self.resume()
        self.assertEqual(len(self.prompts), 1)

    def test_pause_or_environment_stop_is_rechecked_after_confirmation(self):
        state = self.prepare_pause("BLOCKED", "environment_failure")

        def change(prompt):
            self.assertIn("environment", prompt.lower())
            state.data["events"][-1]["code"] = "configuration_required"
            state.save()
            return "yes"

        with self.assertRaisesRegex(Blocked, "F001|changed during confirmation"):
            self.resume(change)

    def terminal_plan(self):
        def invoke(role, model, prompt, cwd, schema):
            _, key, _, stage, _ = prompt.split(maxsplit=4)
            self.calls.append((key, stage))
            payload = {"task_id": key, "stage": stage, "verdict": "DELIVERED", "changes": [],
                       "report": "Synthetic report.", **fixture.response(key, stage)}
            if "previous_findings" in json.loads(schema.read_text())["required"]:
                payload["previous_findings"] = []
            process = providers.ProcessResult(["fake"], 0, 0.01, "", "")
            return providers.AgentResult(process, payload, model["model"], {}, "fake-session")

        self.enterContext(patch.object(providers.Providers, "invoke", side_effect=invoke))
        plan = self.home / "plan.json"
        plan.write_text(json.dumps(self.doc))
        self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.enterContext(patch.object(app, "terminal_answer", side_effect=self.ask))
        return plan

    def test_ctrl_c_during_the_source_check_of_part_two_resumes_from_the_original_checkout(self):
        self.resume_source_check("feature", attended=True)

    def test_resume_from_fresh_terminal_after_final_approval_before_second_commit(self):
        plan = self.terminal_plan()
        create = app.commit.create

        def interrupt(root, planned):
            if planned["task"] == "F002":
                raise KeyboardInterrupt
            return create(root, planned)

        with patch.object(app.commit, "create", interrupt):
            result = app.main(["feature", str(plan), "--auto", "--name", "Pilot"], self.root)
        self.assertEqual(result, 130, self.out.getvalue())
        key, = private.unfinished(self.root)
        clone = private.location(self.root, key)
        pin = private.restore(self.root, clone, self.cfg)["pin"]
        first = managed.git(clone, "rev-parse", "HEAD")
        state = clone / ".verrun/local/F002/state.json"
        approved = json.loads(state.read_text())
        self.assertEqual(approved["stage"], "COMPLETED")
        self.assertNotIn("engine_commit", approved)
        self.assertFalse(managed.git(clone, "branch", "--list", "verrun/F002"))
        with self.assertRaisesRegex(Blocked, "commit F002.*run-all"):
            app.main(["run-all", "--isolated", "--integrate", pin], clone)
        self.assertFalse(managed.git(clone, "branch", "--list", "verrun/F002"))
        unknown = state.parent / "final-review-lost/result.json"
        unknown.parent.mkdir()
        unknown.write_text(json.dumps({"stage": "final-review", "unfinished": True}))
        with self.assertRaisesRegex(Blocked, "unknown outcome"):
            app.main(["feature", "--resume", key], self.root)
        unknown.unlink()
        state.write_text(json.dumps(dict(approved, engine_commit={"sha": first})))
        with self.assertRaisesRegex(Blocked, "Restore verrun/F002"):
            app.main(["feature", "--resume", key], self.root)
        state.write_text(json.dumps(approved))

        # No in-memory executor, provider session or terminal consent survives.
        script = """
import sys
from unittest.mock import patch
from verrun import main as app, providers
def answer(text):
    print(text)
    return sys.argv[1] if "Create this branch and commit?" in text else "yes"
with (patch.object(app, "at_terminal", return_value=True),
      patch.object(app.ui, "in_ci", return_value=False),
      patch.object(app, "terminal_answer", side_effect=answer),
      patch.object(providers, "executable_for", side_effect=AssertionError("real provider")),
      patch.object(providers.Providers, "invoke", side_effect=AssertionError("repeated call"))):
    sys.exit(app.main(["feature", "--resume", "verrun/pilot"]))
"""
        def resume(answer):
            return subprocess.run([sys.executable, "-B", "-c", script, answer], cwd=self.root,
                                  env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        declined = resume("")
        self.assertNotEqual(declined.returncode, 0)
        self.assertIn("Create this branch and commit?", declined.stdout)
        self.assertIn("feature --resume verrun/pilot", declined.stdout)
        self.assertNotIn("verrun commit F002", declined.stdout)
        self.assertFalse(managed.git(clone, "branch", "--list", "verrun/F002"))
        self.assertFalse(managed.git(self.root, "branch", "--list", "verrun/pilot"))
        self.assertEqual(json.loads(state.read_text())["approvals"], approved["approvals"])
        completed = resume("yes")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("Checking all deliveries together", completed.stdout)
        self.assertNotIn("git merge --ff-only verrun/F002", completed.stdout)
        tip = managed.git(self.root, "rev-parse", "verrun/pilot")
        self.assertEqual(managed.git(self.root, "rev-parse", tip + "^"), first)
        self.assertEqual(managed.git(self.root, "rev-parse", first + "^"), self.start)
        self.assertEqual(private.restore(self.root, clone, self.cfg)["pin"], pin)
        self.assertEqual(json.loads(state.read_text())["approvals"], approved["approvals"])
        self.assertNotEqual(resume("yes").returncode, 0)
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), self.start)
        self.assertEqual(managed.git(self.root, "rev-parse", "verrun/pilot"), tip)

    def test_declining_next_local_build_cannot_create_a_missing_first_commit(self):
        plan = self.terminal_plan()
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "both_streams_terminal", return_value=True):
            with patch.object(app.commit, "create", side_effect=KeyboardInterrupt):
                result = app.main(["feature", str(plan), "--auto", "--name", "Pilot"], self.root)
            self.assertEqual(result, 130, self.out.getvalue())
            key, = private.unfinished(self.root)
            clone = private.location(self.root, key)
            before = list(self.calls)
            with patch.object(app, "terminal_answer", return_value="") as answer:
                self.assertEqual(app.main(["feature", "--resume", key], self.root), app.STOPPED)
            answer.assert_called_once()
            self.assertIn("F002", answer.call_args.args[0])
            self.assertFalse(managed.git(clone, "branch", "--list", "verrun/F001"))
            self.assertEqual(before, self.calls)

    def test_ctrl_c_during_the_source_check_of_an_isolated_refactor_also_rechecks_part_two(self):
        self.resume_source_check("refactor", attended=False)

    def resume_source_check(self, kind, *, attended):
        plan = self.terminal_plan()
        checked = []

        def check(root, cfg, local, cache, task, key, say, **kwargs):
            checked.append(key)
            if key == "F002" and checked.count(key) == 1:
                raise KeyboardInterrupt
            return True

        with patch.object(isolated_java, "needs_local_builds", return_value=attended), \
                patch.object(app, "both_streams_terminal", return_value=True), \
                patch.object(app.precheck, "gate", side_effect=check):
            result = app.main([kind, str(plan), "--auto", "--name", "Pilot"], self.root)
            self.assertNotEqual(result, 0, self.out.getvalue())
            self.assertEqual(checked, ["F001", "F002"])
            before = list(self.calls)
            self.assertEqual({key for key, _ in before}, {"F001"})
            key, = private.unfinished(self.root)
            clone = private.location(self.root, key)
            pin = private.restore(self.root, clone, self.cfg)["pin"]
            self.assertEqual(app.main(["run-all", "--isolated", "--integrate", pin], clone), 2)
            self.assertIn("Batch stopped at F002", self.out.getvalue())
            self.assertEqual(self.calls, before)
            start = self.out.tell()
            self.assertEqual(app.main(["feature", "--resume", "Pilot"], self.root), 0, self.out.getvalue())
        self.assertEqual(checked, ["F001", "F002", "F002"])
        self.assertEqual(self.calls[len(before):], [("F002", stage) for stage in
                                                   ("refine", "tests", "implement", "final-review")])
        self.assertIn("owner-paused", self.prompts[-1])
        self.assertIn("Part 2/2 · F002", self.out.getvalue()[start:])
        self.assertNotIn("Part 1/2", self.out.getvalue()[start:])
        self.assertEqual(private.restore(self.root, clone, self.cfg)["pin"], pin)
        self.assertEqual(managed.git(self.root, "rev-list", "--count", "HEAD..verrun/pilot"), "2")

    def test_ctrl_c_during_second_build_resumes_only_that_part_with_original_order(self):
        plan = self.terminal_plan()
        original = Workflow.implement

        def interrupt(flow, stage):
            if flow.task["id"] == "F002" and stage == "GREEN_VERIFICATION":
                raise KeyboardInterrupt
            return original(flow, stage)

        with patch.object(Workflow, "implement", interrupt):
            self.assertEqual(app.main(["feature", str(plan), "--auto", "--name", self.args.feature_name],
                                      self.root), 130, self.out.getvalue())
        self.key, = private.unfinished(self.root)
        self.assertIn("feature --resume verrun/bedre-saksoversikt", self.out.getvalue())
        self.assertIn("Private work saved.", self.out.getvalue())
        advice = self.out.getvalue().split("Private work saved.")[-1]
        self.assertNotIn("resume F002", advice)
        self.assertNotIn("verrun setup", advice)
        clone = private.location(self.root, self.key)
        first = managed.git(clone, "rev-parse", "HEAD")
        before = list(self.calls)
        pin = private.restore(self.root, clone, self.cfg)["pin"]
        self.assertEqual(app.main(["run-all", "--isolated", "--integrate", pin], clone), 2)
        self.assertIn("Batch stopped at F002", self.out.getvalue())
        self.assertEqual(self.calls, before)
        self.assertEqual(app.main(["rename", self.key, "Nytt navn"], self.root), 0, self.out.getvalue())
        start = self.out.tell()
        self.assertEqual(app.main(["feature", "--resume", "Nytt navn"], self.root), 0, self.out.getvalue())
        self.assertEqual(private.restore(self.root, clone, self.cfg)["pin"], pin)
        self.assertIn("Part 2/2 · F002", self.out.getvalue()[start:])
        self.assertNotIn("Part 1/2", self.out.getvalue()[start:])
        self.assertIn("Nytt navn", self.prompts[-1])
        self.assertIn("F002", self.prompts[-1])
        self.assertEqual(self.calls[len(before):], [("F002", "final-review")])
        self.assertEqual(managed.git(clone, "rev-parse", "HEAD^"), first)
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), self.start)
        self.assertEqual(managed.git(self.root, "rev-parse", "verrun/bedre-saksoversikt"),
                         managed.git(clone, "rev-parse", "HEAD"))
