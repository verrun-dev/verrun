"""Regression tests for startup commit-blocker detection and unified patch/commit next actions."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run as automatic
import test_commit as committing
from verrun import commit, delivery, main as app, precheck, suggest


class StartupCommitBlockerTest(automatic.AutoRun):
    def add_untracked_agents(self):
        (self.root / "AGENTS.md").write_text("# Agents\n\nFollow existing style.\n", encoding="utf-8")

    def cfg(self):
        from verrun.core import load_config
        return load_config(self.root / ".verrun/verrun.toml")

    def test_untracked_agents_md_stops_new_auto_before_first_model_call(self):
        self.add_untracked_agents()
        code, output = self.auto("new", "bug", "Keep path encoding stable", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(self.providers.seen, [], "no model call may start before owner chooses")
        self.assertIn("AGENTS.md", output)
        self.assertIn(delivery.commit_command(["AGENTS.md"]), output)
        self.assertFalse(self.committed())

    def test_suggested_startup_commit_command_commits_all_ten_files_with_spaces_and_preserves_unrelated_staged_file(self):
        blocking_files = ["AGENTS.md", *[f"docs/setup guide {i}.md" for i in range(1, 10)]]
        for rel in blocking_files:
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"# {rel}\n", encoding="utf-8")
        unrelated = self.root / "notes/unrelated staged.txt"
        unrelated.parent.mkdir(parents=True, exist_ok=True)
        unrelated.write_text("keep staged\n", encoding="utf-8")
        self.git("add", "--", "notes/unrelated staged.txt")
        head_before = self.git("rev-parse", "HEAD")

        code, output = self.auto("new", "bug", "Keep path encoding stable", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(self.providers.seen, [], "no model call may start before owner chooses")
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before, "Verrun must not run the commit itself")
        for rel in blocking_files:
            self.assertIn(rel, output)
        self.assertEqual(
            self.git("-c", "core.quotePath=false", "diff", "--cached", "--name-only").splitlines(),
            ["notes/unrelated staged.txt"],
        )

        cmd_line = next(
            (line.strip() for line in output.splitlines()
             if line.strip().startswith("git --literal-pathspecs add -A -- ")),
            None,
        )
        self.assertIsNotNone(cmd_line, output)
        subprocess.run(["/bin/sh", "-c", cmd_line], cwd=self.root, check=True)

        committed_files = sorted(
            self.git("-c", "core.quotePath=false", "show", "--name-only", "--format=", "HEAD").splitlines()
        )
        self.assertEqual(committed_files, sorted(blocking_files))
        self.assertEqual(
            self.git("-c", "core.quotePath=false", "diff", "--cached", "--name-only").splitlines(),
            ["notes/unrelated staged.txt"],
        )

        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state()["stage"], "COMPLETED", output)
        self.assertTrue(self.committed())
        self.assertEqual(
            self.git("-c", "core.quotePath=false", "diff", "--cached", "--name-only").splitlines(),
            ["notes/unrelated staged.txt"],
        )

    def test_untracked_agents_md_in_precheck_note_names_file(self):
        self.add_untracked_agents()
        note = precheck.uncommitted_note(self.root, self.cfg())
        self.assertIsNotNone(note)
        self.assertIn("AGENTS.md", note)

    def test_owner_can_choose_patch_delivery_before_first_model_call_and_finish(self):
        self.add_untracked_agents()
        self.terminal = True
        self.look = "p\n"
        code, output = self.auto("new", "bug", "Keep path encoding stable", "--auto")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.state()["stage"], "COMPLETED", output)
        self.assertTrue(self.state().get("patch_delivery"))
        self.assertFalse(self.committed())
        self.assertIn("git apply", output)
        self.assertNotIn("./verrun commit F001", output)

    def test_resume_auto_from_backlog_stops_before_first_model_call(self):
        self.add_untracked_agents()
        self.ok("new", "bug", "Keep path encoding stable", "--non-interactive")
        self.assertEqual(self.flow().data["stage"], "BACKLOG")
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual(self.providers.seen, [])
        self.assertIn("AGENTS.md", output)

    def test_suggest_records_commit_blockers(self):
        from verrun.providers import AgentResult, ProcessResult

        class FakeSuggestProvider:
            def ready(self, model, cwd):
                pass

            def invoke(self, role, model, prompt, cwd, schema):
                payload = {"report": "ok", "suggestions": []}
                return AgentResult(ProcessResult(["fake"], 0, 0.1, "", ""), payload, model["model"], {}, None)

        self.add_untracked_agents()
        cfg = self.cfg()
        found = suggest.search(self.root, cfg, self.root / ".verrun/local",
                               FakeSuggestProvider(), None, (None, []))
        self.assertIsNotNone(found.get("commit_blockers"))
        self.assertIn("AGENTS.md", found["commit_blockers"]["files"])
        rendered = suggest.text(found)
        self.assertIn("AGENTS.md", rendered)
        self.assertIn("Local commit blocked", rendered)


class PatchDeliveryNextActionTest(committing.Committing):
    committed = False

    def next_step(self):
        return json.loads(self.ok("status", "F001", "--json"))["tasks"][0]["next"]

    def apply_candidate(self, *, partial=False, stage=False):
        edits = self.flow().data["edits"]
        names = sorted(edits)
        chosen = names[:1] if partial else names
        for name in chosen:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(edits[name], encoding="utf-8")
        if stage:
            self.git("add", "--", *chosen)

    def test_unapplied_applied_staged_and_partial_patch_states(self):
        self.completed()
        diff_rel = (self.flow().state.directory / "candidate.diff").relative_to(self.root).as_posix()

        # 1. unapplied
        self.assertEqual(commit.patch_status(self.root, self.flow().data), "unapplied")
        step = self.next_step()
        self.assertEqual(step["commands"], [f"git apply {diff_rel}"])
        self.assertNotIn("./verrun commit F001", self.ok("status", "F001"))
        code, err = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn(f"git apply {diff_rel}", self.err.getvalue())

        # 2. applied (unstaged)
        self.apply_candidate()
        self.assertEqual(commit.patch_status(self.root, self.flow().data), "applied")
        step = self.next_step()
        self.assertEqual(step["commands"], ["git diff"])
        self.assertNotIn("./verrun commit F001", self.ok("status", "F001"))
        code, _ = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn("Next: git diff", self.err.getvalue())

        # 3. staged
        self.apply_candidate(stage=True)
        self.assertEqual(commit.patch_status(self.root, self.flow().data), "staged")
        step = self.next_step()
        self.assertEqual(step["commands"], ["git diff --cached"])
        self.assertNotIn("./verrun commit F001", self.ok("status", "F001"))
        code, _ = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn("Next: git diff --cached", self.err.getvalue())

    def test_partial_patch_recommends_git_diff_head(self):
        self.completed()
        # Modify one candidate file away from both baseline and candidate content.
        target_name = sorted(self.flow().data["edits"])[0]
        target = self.root / target_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("partial manual edit\n", encoding="utf-8")
        self.assertEqual(commit.patch_status(self.root, self.flow().data), "partial")
        step = self.next_step()
        self.assertEqual(step["commands"], ["git diff HEAD"])
        self.assertNotIn("./verrun commit F001", self.ok("status", "F001"))

    def test_approve_never_suggests_verrun_commit_when_blocked(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.answer = True
        output = self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertNotIn("./verrun commit F001", output)
        self.assertIn("No local commit is offered", output)


if __name__ == "__main__":
    unittest.main()
