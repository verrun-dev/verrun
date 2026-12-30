"""A batch owns an independent clone. Exercise the real Git transaction with no live providers."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main as app
from verrun.core import Blocked, State, load_config
from verrun.intake import load_tasks
from verrun.providers import Providers


def part(n):
    needs = [f"F{n-1:03}"] if n > 1 else []
    return {"id": f"F{n:03}", "title": f"Add number step {n}", "requirements": [f"R{n}"],
            "dependencies": needs, "requires_source": needs,
            "implementation_files": [f"src/step{n}.py"], "test_files": [f"tests/test_step{n}.py"]}


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


class FeatureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.tmp), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(self.tmp)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no real models")))
        self.source, self.dest = self.tmp / "source", self.tmp / "private"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.source,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.acceptance = "acceptance/whole.py"
        (self.source / "acceptance").mkdir()
        (self.source / self.acceptance).write_text("raise SystemExit(0)\n")
        git(self.source, "init", "-qb", "main")
        git(self.source, "add", "-A")
        git(self.source, "-c", "user.name=Test", "-c", "user.email=owner@example.invalid", "commit", "-qm", "base")
        self.base = git(self.source, "rev-parse", "HEAD")
        self.file = self.tmp / "plan.json"
        self.file.write_text(json.dumps({"version": 1, "requirements": ["R1", "R2"], "parts": [part(2), part(1)]}))

    def cli(self, root, *args):
        with redirect_stdout(StringIO()) as out:
            rc = app.main(list(args), root)
        self.assertEqual(rc, 0, out.getvalue())
        return json.loads(out.getvalue())

    def prepare(self):
        data = self.cli(self.source, "feature", str(self.file), "--prepare", str(self.dest),
                        "--acceptance", self.acceptance, "--json")
        self.pin = data["pin"]
        self.flags = ["run-all", "--isolated", "--integrate", self.pin]
        self.local = self.dest / ".verrun/local"

    def test_preview_then_prepare_and_recheck_the_private_queue(self):
        preview = self.cli(self.source, "feature", str(self.file), "--json")
        self.assertEqual([p["id"] for p in preview["parts"]], ["F001", "F002"])
        self.assertFalse(self.dest.exists())
        self.prepare()
        self.assertEqual(git(self.dest, "remote"), "")
        self.assertTrue(git(self.dest, "branch", "--show-current").startswith("verrun/batch/"))
        self.assertFalse((self.dest / ".verrun/verrun.local.toml").exists())
        self.assertEqual(git(self.dest, "status", "--porcelain"), "")
        self.assertEqual(git(self.source, "rev-parse", "HEAD"), self.base)
        self.assertFalse((self.source / ".verrun/local").exists())
        self.assertEqual(git(self.source, "branch", "--format=%(refname:short)"), "main")
        check = self.cli(self.dest, *self.flags, "--dry-run", "--json")
        self.assertEqual(check["remaining"], ["F001", "F002"])
        self.assertFalse((self.local / "batch/progress.json").exists())
        with self.assertRaises(Blocked):
            app.main(["check", "--integrated", self.pin], self.dest)
        with self.assertRaises(Blocked):
            app.main(["run-all", "--integrate", self.pin], self.dest)
        with self.assertRaises(Blocked):
            app.main([*self.flags, "--priority", "P1"], self.dest)

    def deleting_plan(self):
        """The last part removes src/calc.py, a file of the fixture that it carries."""
        last = {**part(2), "implementation_files": ["src/step2.py", "src/calc.py"],
                "carries": ["src/calc.py"], "deletes": ["src/calc.py"]}
        self.file.write_text(json.dumps({"version": 1, "requirements": ["R1", "R2"], "parts": [part(1), last]}))

    def test_a_refactoring_pins_the_deletions_of_its_last_part(self):
        self.deleting_plan()
        preview = self.cli(self.source, "feature", str(self.file), "--kind", "refactor", "--json")
        self.assertEqual([p.get("deletes") for p in preview["parts"]], [None, ["src/calc.py"]])
        data = self.cli(self.source, "feature", str(self.file), "--kind", "refactor", "--prepare", str(self.dest),
                        "--acceptance", self.acceptance, "--json")
        order = json.loads((self.dest / ".verrun/local/batch/order.json").read_text())
        self.assertEqual([p.get("delete_files") for p in order["parts"]], [None, ["src/calc.py"]])
        key = data["registered"]["F002"]
        spec = (self.dest / f".verrun/local/tasks/{key}/SPEC.md").read_text()
        self.assertIn("Delete: src/calc.py", spec)
        self.assertTrue((self.dest / "src/calc.py").is_file())

    def test_existing_empty_source_is_rejected_before_registering_a_deletion(self):
        self.deleting_plan()
        (self.source / "src/calc.py").write_bytes(b"")
        git(self.source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qam", "empty")
        with self.assertRaisesRegex(Blocked, "non-empty source"):
            app.main(["feature", str(self.file), "--kind", "refactor", "--prepare", str(self.dest),
                      "--acceptance", self.acceptance], self.source)
        self.assertFalse(self.dest.exists())

    def test_direct_resume_enforces_the_order_before_changing_the_request(self):
        from verrun import providers
        from verrun.intake import HEADINGS

        self.prepare()
        spec = self.local / "tasks/F001/SPEC.md"
        before = spec.read_bytes()
        schemas = []

        def wrong_scope(role, model, prompt, cwd, schema):
            schemas.append(schema.read_text())
            report = "# F001 · Add number step 1\n" + "".join(f"\n## {h}\n\nSynthetic scope.\n" for h in HEADINGS)
            detail = {"outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
                      "title": "Add number step 1", "paths": ["src/calc.py"], "test_files": ["tests/test_step1.py"],
                      "implementation_files": ["src/other.py"], "findings": ["src/calc.py exists"],
                      "red_suite": None, "test_updates": []}
            payload = {"task_id": "F001", "stage": "refine", "verdict": "DELIVERED", "changes": [],
                       "report": report, "refinement": detail}
            proc = providers.ProcessResult(["fake"], 0, 0.01, "", "")
            return providers.AgentResult(proc, payload, model["model"], {}, "fake")

        self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app, "terminal_answer", return_value="yes"))
        with patch.object(Providers, "ready", return_value="fake"), patch.object(Providers, "invoke", side_effect=wrong_scope):
            with redirect_stdout(StringIO()) as out:
                code = app.main(["resume", "F001", "--auto", "--subscription-only", "--authorize-claude"], self.dest)
        self.assertEqual(code, app.STOPPED, out.getvalue())
        self.assertEqual(len(schemas), 2, out.getvalue())
        self.assertIn("two writer lists exactly", schemas[0])
        self.assertIn("pinned file lists", out.getvalue())
        self.assertEqual(spec.read_bytes(), before)
        self.assertFalse(json.loads((self.local / "F001/state.json").read_text())["approvals"])

    def test_private_clone_keeps_the_chosen_gates_without_copying_any_consents(self):
        settings = Path(".verrun/verrun.local.toml")
        (self.source / settings).write_text('[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n'
                                            '[strictness]\nprofile = "flow"\napprovals = "manual"\nmax_files = 9\n')
        self.prepare()
        cfg = load_config(self.dest / ".verrun/verrun.toml")
        self.assertEqual(cfg["strictness"], {"profile": "flow", "approvals": "manual", "max_files": 9})
        self.assertNotIn("[verrun]", (self.dest / settings).read_text())
        self.cli(self.dest, *self.flags, "--dry-run", "--json")
        (self.dest / settings).unlink()
        with self.assertRaisesRegex(Blocked, "pinned approval"):
            app.main([*self.flags, "--dry-run"], self.dest)

    def test_only_a_refactoring_may_delete_files(self):
        self.deleting_plan()
        for flags in ((), ("--kind", "feature")):
            with self.subTest(flags=flags):
                with self.assertRaises(Blocked) as caught:
                    app.main(["feature", str(self.file), *flags, "--json"], self.source)
                self.assertIn("--kind refactor", str(caught.exception))
        self.assertFalse(self.dest.exists())

    def test_an_order_without_deletions_is_registered_as_before(self):
        self.prepare()
        order = json.loads((self.local / "batch/order.json").read_text())
        self.assertFalse(any("delete_files" in p for p in order["parts"]))

    def test_rejects_untrusted_or_ambiguous_destination(self):
        for dest, file in [(self.source / "child", self.acceptance), (self.tmp, self.acceptance),
                           (self.dest, "src/calc.py"), (self.dest, "not-tracked.py")]:
            with self.subTest(dest=dest, file=file), self.assertRaises(Blocked):
                app.main(["feature", str(self.file), "--prepare", str(dest), "--acceptance", file], self.source)
        self.assertFalse((self.source / "child").exists())
        self.assertFalse(self.dest.exists())

    def test_rejects_modified_parts_and_owner_check_before_dispatch(self):
        self.prepare()
        files = ["tasks/F002/intake.json", "tasks/F001/SPEC.md", "batch/order.json"]
        for path in [*(self.local / x for x in files), self.dest / self.acceptance]:
            old = path.read_bytes()
            path.write_bytes(old + b" ")
            with self.subTest(file=path), self.assertRaises(Blocked):
                app.main(self.flags, self.dest)
            path.write_bytes(old)
        with self.assertRaises(Blocked):
            app.main([*self.flags[:-1], "0" * 64], self.dest)
        git(self.dest, "switch", "-qc", "other")
        with self.assertRaises(Blocked):
            app.main(self.flags, self.dest)

    def test_prepare_refuses_untracked_ignored_and_linked_support_files(self):
        helper = self.source / "acceptance/extra.py"
        helper.write_text("ok = 1\n")
        with self.assertRaisesRegex(Blocked, "differs from the last commit"):
            self.prepare()
        (self.source / ".git/info").mkdir(exist_ok=True)
        (self.source / ".git/info/exclude").write_text("acceptance/extra.py\n")
        with self.assertRaisesRegex(Blocked, "differs from the last commit"):
            self.prepare()
        helper.unlink()
        link = self.source / "acceptance/link.py"
        link.symlink_to("whole.py")
        git(self.source, "add", str(link))
        git(self.source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "link")
        with self.assertRaisesRegex(Blocked, "not an ordinary file"):
            self.prepare()
        self.assertFalse(self.dest.exists())

    def test_pinned_start_protects_a_version_one_order_against_committed_and_ignored_helpers(self):
        helper = "acceptance/OwnerCheck.java"
        (self.source / helper).write_text("class OwnerCheck {}\n")
        git(self.source, "add", helper)
        git(self.source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "helper")
        self.prepare()
        order = json.loads((self.local / "batch/order.json").read_text())
        self.assertEqual(1, order["version"])
        self.cli(self.dest, *self.flags, "--dry-run", "--json")
        extra = self.dest / "acceptance/ignored.java"
        (self.dest / ".git/info").mkdir(exist_ok=True)
        (self.dest / ".git/info/exclude").write_text("acceptance/ignored.java\n")
        extra.write_text("class Other {}\n")
        with self.assertRaisesRegex(Blocked, "differs from the last commit"):
            app.main([*self.flags, "--dry-run"], self.dest)
        extra.unlink()
        path = self.dest / helper
        path.write_text("class Replaced {}\n")
        git(self.dest, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qam", "replace")
        with self.assertRaisesRegex(Blocked, "support files changed"):
            app.main(["check", "--integrated", self.pin], self.dest)
        self.assertFalse((self.local / "batch/progress.json").exists())

    def test_unauthorized_checkout_and_interrupted_work_never_start(self):
        self.prepare()
        cfg = load_config(self.dest / ".verrun/verrun.toml")
        load_tasks(self.dest, cfg)
        state = State(self.local / "F001", cfg["tasks"]["F001"])
        state.move("PAUSED", "owner paused")
        with patch.object(app, "IsolatedExecution") as backend:
            self.assertEqual(app.main(self.flags, self.dest), app.STOPPED)
            backend.assert_not_called()
        with self.assertRaises(Blocked):
            app.main(self.flags, self.source)

    def test_registers_42_source_and_test_files_in_an_independent_clone(self):
        from verrun import feature_plan, scope_advice
        self.assertEqual(feature_plan.MAX_FILES, scope_advice.FILE_LIST_LIMIT)
        self.assertEqual(feature_plan.OWNER_FILES, scope_advice.SCOPE_REVIEW_FILES)
        steps = [part(n) for n in range(1, 8)]
        for index, step in enumerate(steps):
            step["description"] = "## Acceptance\n\nCheck ticket counts and discounts separately."
            step["implementation_files"] += [f"src/tickets/rule{index}_{n}.py" for n in range(4)]
        self.file.write_text(json.dumps({"version": 1, "requirements": [f"R{n}" for n in range(1, 8)],
                                         "parts": steps[::-1]}))
        self.prepare()
        self.assertIn("Check ticket counts", (self.local / "tasks/F001/SPEC.md").read_text())
        self.assertEqual(self.cli(self.dest, *self.flags, "--dry-run", "--json")["remaining"],
                         [step["id"] for step in steps])

    def test_no_clone_if_titles_collide_or_file_would_shadow_local_work(self):
        plan = json.loads(self.file.read_text())
        old = self.file.read_bytes()
        for a, b in [("Step one", "# Step! ONE."), ("A"*140+"x", "A"*140+"y"), ("## ", "Test")]:
            plan["parts"][0]["title"], plan["parts"][1]["title"] = a, b
            self.file.write_text(json.dumps(plan))
            with self.assertRaises(Blocked):
                self.prepare()
            self.assertFalse(self.dest.exists())
        self.file.write_bytes(old)
        (self.source / "src/step1.py").write_text("original = 1")
        with self.assertRaises(Blocked):
            self.prepare()
        self.assertFalse(self.dest.exists())

    def test_automatic_changelog_is_in_size_review_and_pinned_scope(self):
        file = self.source / ".verrun/verrun.toml"
        file.write_text(file.read_text().replace('["README.md"', '["CHANGELOG.md", "README.md"'))
        (self.source / "CHANGELOG.md").write_text("## Unreleased\n")
        git(self.source, "add", "-A")
        git(self.source, "-c", "user.name=Test", "-c", "user.email=owner@example.invalid", "commit", "-qm", "log")
        data = json.loads(self.file.read_text())
        data["parts"][0]["implementation_files"] += [f"src/p{n}.py" for n in range(13)]
        self.file.write_text(json.dumps(data))
        plan = self.cli(self.source, "feature", "--plan", str(self.file), "--json")
        self.assertEqual(plan["owner_review"], ["F002"])
        self.prepare()
        order = json.loads((self.local / "batch/order.json").read_text())
        self.assertTrue(all("CHANGELOG.md" in p["implementation_files"] for p in order["parts"]))

    def test_delivery_needs_new_files_and_forbids_unapproved_edits(self):
        from verrun.cli_commands.batch_order import delivered_files
        detail = part(1)
        edits = {"src/step1.py": "def one(): return 1"}
        data = {"baseline": {"manifest": {}}, "edits": edits}
        self.assertFalse(delivered_files(detail, data))
        edits["tests/test_step1.py"] = "assert one() == 1"
        self.assertTrue(delivered_files(detail, data))
        edits["src/unplanned.py"] = "x = 1"
        self.assertFalse(delivered_files(detail, data))

    def test_only_the_exact_delivered_deletions_satisfy_the_order(self):
        from verrun.cli_commands.batch_order import delivered_files
        from verrun.kernel import sha
        path = "src/legacy.py"
        detail = {"implementation_files": [path], "test_files": [], "delete_files": [path]}
        edits = {path: ""}
        data = {"baseline": {"manifest": {path: {"kind": "F", "sha256": sha(b"old")}}},
                "edits": edits, "refinement": detail}
        self.assertTrue(delivered_files(detail, data))
        self.assertFalse(delivered_files({**detail, "delete_files": []}, data))
        edits[path] = "different"
        self.assertFalse(delivered_files(detail, data))
        edits.clear()
        self.assertFalse(delivered_files(detail, data))

    def controller(self):
        from verrun.cli_commands.batch_integrate import Integration
        self.prepare()
        cfg = load_config(self.dest / ".verrun/verrun.toml")
        load_tasks(self.dest, cfg)
        return Integration(self.dest, self.local, cfg, self.pin)

    def test_lock_and_progress_changes_stop_the_next_transition(self):
        from verrun.cli_commands.batch_integrate import exclusive
        batch = self.controller()
        with exclusive(self.local), self.assertRaises(Blocked):
            batch.run(lambda p: self.fail("busy"))
        (self.dest / "README.md").write_text("keep this work")
        git(self.dest, "add", "README.md")
        with self.assertRaises(Blocked):
            batch.run(lambda p: self.fail("dirty index"))
        self.assertEqual((self.dest / "README.md").read_text(), "keep this work")

    def test_interruption_before_git_resumes_once(self):
        self.interrupt(after_git=False)

    def test_interruption_after_git_resumes_once(self):
        self.interrupt(after_git=True)

    def interrupt(self, after_git):
        from verrun.cli_commands import batch_integrate
        from verrun.core import write_json
        batch = self.controller()
        git(self.dest, "switch", "-qc", "verrun/F001")
        git(self.dest, "-c", "user.name=Test", "-c", "user.email=owner@example.invalid",
            "commit", "--allow-empty", "-qm", "fixture")
        tip = git(self.dest, "rev-parse", "HEAD")
        git(self.dest, "switch", "-q", batch.plan["branch"])
        calls = []

        def dispatch(step):
            key = step["id"]
            calls.append(key)
            if key == "F002":
                return 1
            state = State(self.local / key, batch.cfg["tasks"][key])
            state.data["stage"] = "COMPLETED"  # Only the journal is under test here.
            state.save()
            return 0

        def crash(path, state):
            if after_git and state["applied"]:
                raise KeyboardInterrupt()
            write_json(path, state)
            if not after_git and state["pending"]:
                raise KeyboardInterrupt()

        with patch.object(batch, "tip", return_value=tip):
            with patch.object(batch_integrate, "write_json", side_effect=crash), self.assertRaises(KeyboardInterrupt):
                batch.run(dispatch)
            self.assertEqual(git(self.dest, "rev-parse", "HEAD"), tip if after_git else self.base)
            self.assertEqual(batch.preview()["pending"], tip)
            self.assertEqual(batch.run(dispatch), 1)
            self.assertEqual(calls, ["F001", "F002"])
            self.assertEqual(git(self.dest, "rev-list", "--count", self.base + "..HEAD"), "1")
            self.assertEqual(batch.preview()["applied"], [tip])
            with patch.object(batch, "tip", return_value="0"*40), self.assertRaises(Blocked):
                batch.run(lambda p: self.fail("previous evidence changed"))
            def edit_progress(part):
                batch.file.write_text("{}")
                return 0
            with self.assertRaises(Blocked):
                batch.run(edit_progress)
            self.assertEqual(batch.file.read_text(), "{}")

    def test_manual_approval_refuses_drift_before_asking_the_owner(self):
        from types import SimpleNamespace
        batch = self.controller()
        detail = {**part(1), "implementation_files": ["src/step1.py", "src/new.py"]}
        flow = SimpleNamespace(root=self.dest, cfg=batch.cfg, task=batch.cfg["tasks"]["F001"],
                               data={"stage": "REFINED", "refinement": detail})
        with self.assertRaisesRegex(Blocked, "pinned feature"):
            app.approval_boundary(flow, "baseline")

    def test_changed_clone_policy_stops_before_registering_a_part(self):
        from verrun.cli_commands import feature
        clone = feature._clone

        def changed(*args):
            clone(*args)
            config = self.dest / ".verrun/verrun.toml"
            config.write_text(config.read_text().replace('prefixes = ["src/", "tests/"]', 'prefixes = ["tests/"]'))

        with patch.object(feature, "_clone", side_effect=changed), self.assertRaises(Blocked):
            self.prepare()
        self.assertFalse((self.dest / ".verrun/local/tasks").exists())

    def test_changelog_slot_is_shared_with_refinement(self):
        from verrun import intake
        file = self.source / ".verrun/verrun.toml"
        (self.source / "CHANGELOG.md").write_text("## Unreleased\n")
        cfg = load_config(file)
        paths = [f"src/part{i}.py" for i in range(16)]
        self.assertEqual(intake.with_changelog(self.source, cfg, paths[:15]), paths[:15])
        file.write_text(file.read_text().replace('["README.md"', '["CHANGELOG.md", "README.md"'))
        cfg = load_config(file)
        self.assertEqual(intake.with_changelog(self.source, cfg, paths[:15]), paths[:15] + ["CHANGELOG.md"])
        self.assertEqual(intake.with_changelog(self.source, cfg, paths), paths)
