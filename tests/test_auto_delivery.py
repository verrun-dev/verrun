"""An automatic run succeeds only for the approved Git tree on the task's branch."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import commit, main as app
from verrun.core import State, load_config
from verrun.intake import load_tasks, register
from verrun.workflow import Workflow


class AutoDeliveryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.local = self.root / ".verrun/local"
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "baseline")

    def git(self, *args):
        return commit.text(self.root, *args, local_only=True)

    def cli(self, *args, terminal=False):
        output = StringIO()
        with patch.object(app, "at_terminal", return_value=terminal), \
                patch.object(app, "both_streams_terminal", return_value=terminal), \
                patch.object(app, "terminal_answer", side_effect=AssertionError("unexpected question")), \
                patch.object(app.Providers, "ready", side_effect=AssertionError("unexpected provider check")), \
                patch.object(app.Providers, "invoke", side_effect=AssertionError("unexpected provider call")), \
                patch.object(app.Quality, "process", side_effect=AssertionError("unexpected build")), \
                redirect_stdout(output), redirect_stderr(output):
            flags = [] if args[0] in {"status", "commit"} else ["--subscription-only"]
            code = app.main([*args, *flags], self.root)
        return code, output.getvalue()

    def completed(self):
        """Use real approval bindings and files with synthetic GREEN and independent review."""
        key, _ = register(self.root, self.cfg, "Describe the calculator", "docs", "P2", [])
        load_tasks(self.root, self.cfg)
        task = self.cfg["tasks"][key]
        state = State(self.local / key, task, "fast")
        data = state.data
        data.update(stage="REFINED", refinement={
            "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
            "title": task["title"], "paths": [], "findings": [], "test_files": [],
            "implementation_files": ["README.md"],
        })
        flow = Workflow(self.root, self.cfg, task, state, None, None)
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        data["edits"] = {"README.md": "# Calculator\n"}
        data.update(stage="FINAL_APPROVAL_REQUIRED", verified_candidate=flow.candidate_hash(),
                    exported_diff=flow.artifact("candidate.diff", flow.diff_text()),
                    gates=[{"gate": "UNITTEST", "passed": True, "tests": 2, "candidate": flow.candidate_hash(),
                            "evidence": "green-evidence-1"}],
                    final_review={"verdict": "APPROVED", "binding": flow.binding(diff=True),
                                  "artifact": flow.artifact("review.md", "Reviewed.\n")})
        flow.approve("final", lambda *_: True)
        return flow

    def test_completed_without_a_commit_stops_on_both_automatic_entry_points(self):
        self.completed()
        for command in ("run", "resume"):
            with self.subTest(command=command):
                code, output = self.cli(command, "F001", "--auto")
                self.assertEqual(code, app.STOPPED, output)
                self.assertNotIn("Automatic run finished", output)

    def test_chosen_patch_still_requires_green_and_an_intact_final_review(self):
        flow = self.completed()
        flow.data["patch_delivery"] = True
        flow.state.save()
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, 0, output)
        self.assertIn("git apply", output)
        green, flow.data["gates"] = flow.data["gates"], []
        flow.state.save()
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        flow.data["gates"] = green
        flow.state.save()
        (flow.state.directory / "review.md").write_text("Changed after approval.\n")
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)

    def test_changed_policy_keeps_history_but_cannot_authorize_a_patch_or_branch_today(self):
        flow = self.completed()
        flow.data["patch_delivery"] = True
        flow.state.save()
        saved = flow.state.file.read_bytes()
        with patch.object(Workflow, "policy_hash", return_value="new-policy"):
            code, output = self.cli("resume", "F001", "--auto")
            self.assertEqual(code, app.STOPPED, output)
            self.assertIn("policy", output.lower())
            self.assertNotIn("git apply", output)
            self.assertEqual(flow.state.file.read_bytes(), saved)
            code, output = self.cli("status", "F001")
            self.assertEqual(code, 0, output)
            self.assertNotIn("git apply", output)
        flow.data.pop("patch_delivery")
        commit.record(flow, commit.create(self.root, commit.plan(flow)))
        with patch.object(Workflow, "policy_hash", return_value="new-policy"):
            code, output = self.cli("resume", "F001", "--auto")
            self.assertEqual(code, app.STOPPED, output)
            self.assertNotIn("Automatic run finished", output)
        self.assertEqual(self.cli("resume", "F001", "--auto")[0], 0)

    def test_uncommitted_baseline_only_offers_a_patch_with_current_evidence(self):
        (self.root / "src/local.py").write_text("# uncommitted baseline\n")
        flow = self.completed()
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1, output)
        self.assertIn("src/local.py", output)
        self.assertEqual(output.count("git apply"), 1, output)
        with patch.object(Workflow, "policy_hash", return_value="new-policy"):
            self.assertNotIn("git apply", self.cli("commit", "F001")[1])
        flow.data["gates"] = []
        flow.state.save()
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1, output)
        self.assertIn("src/local.py", output)
        self.assertNotIn("git apply", output)

    def test_failed_commit_never_recommends_applying_a_changed_patch(self):
        flow = self.completed()
        flow.data["patch_delivery"] = True
        flow.state.save()
        (flow.state.directory / "candidate.diff").write_text("other content")
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1, output)
        self.assertNotIn("git apply", output)
        self.assertNotIn("verified patch", output)

    def test_copied_trailer_on_the_task_branch_does_not_prove_delivery(self):
        flow = self.completed()
        plan = commit.plan(flow)
        plan["edits"] = {"README.md": "# Some other change\n"}
        made = commit.create(self.root, plan)
        self.assertEqual(commit.recorded(self.root, flow.candidate_hash())[0], made)
        for recorded in (False, True):
            with self.subTest(recorded=recorded):
                if recorded:
                    commit.record(flow, made)
                code, output = self.cli("resume", "F001", "--auto")
                self.assertEqual(code, app.STOPPED, output)
                self.assertNotIn("Automatic run finished", output)

    def test_exact_commit_works_with_or_without_a_saved_sha_but_stale_approval_stops(self):
        flow = self.completed()
        made = commit.create(self.root, commit.plan(flow))
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, 0, output)
        commit.record(flow, made)
        code, output = self.cli("run", "F001", "--auto")
        self.assertEqual(code, 0, output)
        flow.data["approvals"]["final"]["binding"]["policy_hash"] = "stale"
        flow.state.save()
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)

    def test_matching_tree_with_an_extra_parent_commit_is_not_the_approved_delivery(self):
        flow = self.completed()
        made = commit.create(self.root, commit.plan(flow))
        moved = self.git("commit-tree", f"{made}^{{tree}}", "-p", made, "-m", commit.trailer(flow.candidate_hash()))
        self.git("update-ref", "refs/heads/verrun/F001", moved, made)
        for recorded in (made, moved):
            with self.subTest(recorded=recorded):
                commit.record(flow, recorded)
                code, output = self.cli("resume", "F001", "--auto")
                self.assertEqual(code, app.STOPPED, output)

    def test_same_content_and_parent_with_a_different_file_mode_stops(self):
        flow = self.completed()
        made = commit.create(self.root, commit.plan(flow))
        blob = self.git("rev-parse", f"{made}:README.md")
        self.git("update-index", "--add", "--cacheinfo", f"100755,{blob},README.md")
        changed = self.git("commit-tree", self.git("write-tree"), "-p", "HEAD",
                           "-m", commit.trailer(flow.candidate_hash()))
        self.git("update-ref", "refs/heads/verrun/F001", changed, made)
        commit.record(flow, changed)
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)

    def test_correct_commit_requires_green_and_intact_review_evidence(self):
        flow = self.completed()
        commit.record(flow, commit.create(self.root, commit.plan(flow)))
        green, flow.data["gates"] = flow.data["gates"], []
        flow.state.save()
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        flow.data["gates"] = green
        flow.state.save()
        (flow.state.directory / "review.md").write_text("Changed after approval.\n")
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)

    def test_unattended_new_stops_before_registration(self):
        for terminal, flags in ((False, []), (True, ["--non-interactive"])):
            with self.subTest(terminal=terminal), patch.object(app, "register", wraps=register) as registration:
                code, output = self.cli("new", "bug", "Fix a sum", "--auto", *flags, terminal=terminal)
                self.assertEqual(code, app.STOPPED, output)
                registration.assert_not_called()
                self.assertFalse((self.local / "tasks").exists())

    def test_unattended_batch_can_preview_but_cannot_start_the_first_task(self):
        key, _ = register(self.root, self.cfg, "Fix a sum", "bug", "P1", [])
        code, output = self.cli("run-all", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(key, output)
        code, output = self.cli("run-all")
        self.assertEqual(code, app.STOPPED, output)
        self.assertFalse((self.local / key / "state.json").exists())
