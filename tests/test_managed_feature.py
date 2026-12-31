"""Managed feature transactions use real private repositories, with no live provider or Maven invocation."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.cli_commands import feature
from verrun.core import Blocked, load_config
from verrun.features import private, runner
from verrun.providers import Providers


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def commit(root):
    git(root, "add", "-A")
    git(root, "-c", "user.name=Test", "-c", "user.email=owner@example.invalid", "commit", "-qm", "fixture")
    return git(root, "rev-parse", "HEAD")


class Fixture(unittest.TestCase):
    key = "feature-012345abcdef"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(self.home)))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no live models")))
        self.root = self.home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        git(self.root, "init", "-qb", "main")
        (self.root / "acceptance.py").write_text("raise SystemExit(0)\n")
        self.start = commit(self.root)
        self.local = Path(".verrun/verrun.local.toml")
        (self.root / self.local).write_text(
            '[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\nlessons = false\n'
            '[roles.developer]\neffort = "high"\n[strictness]\nprofile = "flow"\n')
        self.cfg = load_config(self.root / ".verrun/verrun.toml")


class PrivateTest(Fixture):
    def prepare(self):
        self.target = private.location(self.root, self.key, create=True)
        _, shared = feature.private_clone(self.root, self.cfg, self.target, self.start)
        self.active = private.carry_choices(self.target, self.cfg, shared)
        self.record = private.save(self.root, self.target, self.start, "a" * 64, self.cfg)
        (self.target / "src/extra.py").write_text("answer = 42\n")
        self.tip = commit(self.target)

    def test_only_non_secret_choices_cross_to_the_clone_and_only_one_ref_returns(self):
        self.prepare()
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)
        self.assertEqual(private.location(self.root, self.key), self.target)
        self.assertNotIn("subscription", (self.target / self.local).read_text())
        self.assertNotIn("authorized", (self.target / self.local).read_text())
        self.assertEqual(self.active["roles"]["developer"]["effort"], "high")
        self.assertFalse(self.active["verrun"]["lessons"])
        self.assertEqual(self.active["strictness"]["profile"], "flow")
        self.assertEqual(git(self.target, "remote"), "")
        self.assertEqual(private.restore(self.root, self.target, self.cfg), self.record)
        private.publish(self.root, self.target, self.record, self.key, self.tip)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.start)
        self.assertEqual(git(self.root, "rev-parse", "verrun/" + self.key), self.tip)
        self.assertEqual(git(self.root, "branch", "--show-current"), "main")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertFalse((self.root / "src/extra.py").exists())
        self.assertFalse((self.root / ".git/FETCH_HEAD").exists())

    def test_no_overwrite_on_branch_collision_or_source_drift(self):
        self.prepare()
        git(self.root, "branch", "verrun/" + self.key)
        with self.assertRaisesRegex(Blocked, "Cannot create"):
            private.publish(self.root, self.target, self.record, self.key, self.tip)
        self.assertEqual(git(self.root, "rev-parse", "verrun/" + self.key), self.start)
        (self.root / "src/calc.py").write_text("mine = 1\n")
        with self.assertRaisesRegex(Blocked, "source or its settings"):
            private.publish(self.root, self.target, self.record, self.key, self.tip)
        self.assertEqual((self.root / "src/calc.py").read_text(), "mine = 1\n")

    def test_reject_escape_symlink_and_shared_storage(self):
        with self.assertRaises(Blocked):
            private.location(self.root, "../escape", create=True)
        target = private.location(self.root, self.key, create=True)
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(Blocked):
            private.location(self.root, self.key)
        target.parent.chmod(0o755)
        with self.assertRaisesRegex(Blocked, "0700"):
            private.location(self.root, self.key)


class RunnerTest(Fixture):
    def setUp(self):
        super().setUp()
        self.args = SimpleNamespace(acceptance=None, kind="feature")
        self.part = {"id": "F017", "title": "Add another operation", "requirements": ["R1"],
                     "dependencies": [], "requires_source": [], "implementation_files": ["src/new.py"],
                     "test_files": ["tests/test_new.py"]}
        self.doc = {"version": 1, "requirements": ["R1"], "parts": [self.part]}
        self.specs = {"F017": {"report": "# F017 Test\n\nOriginal F017.", "refinement": {}}}
        self.commands = []
        self.prompts = []
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(runner, "uuid4", return_value=SimpleNamespace(hex=self.key[8:])))

    def stop(self, argv, target, **kwargs):
        self.commands.append((argv, target, kwargs))
        return 2

    def answer(self, prompt):
        self.prompts.append(prompt)
        return "yes"

    def launch(self, command=None):
        return runner.run(self.root, self.cfg, self.args, "feature initial request", self.doc,
                          command=command or self.stop, ask=self.answer, specs=self.specs)

    def test_cli_runs_plan_and_resumes_same_private_order_without_changing_workspace(self):
        from verrun import main as app
        plan = self.home / "plan.json"
        plan.write_text(json.dumps(self.doc))
        launch = app.main
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app, "terminal_answer", side_effect=self.answer), patch.object(app, "main", self.stop):
            self.assertEqual(launch(["feature", "--plan", str(plan)], self.root), 0)
            self.assertFalse(self.commands)
            self.assertEqual(launch(["feature", str(plan), "--auto"], self.root), 2)
            self.assertEqual(launch(["feature", "--resume", self.key], self.root), 2)
            self.assertEqual(len(self.commands), 2)
            self.assertEqual(self.commands[0], self.commands[1])
            self.assertEqual(len(self.prompts), 2)
            self.assertIn("Continue the saved feature", self.prompts[1])
            for conflict in (["--plan", str(plan)], ["--acceptance", "acceptance.py"], ["--kind", "refactor"],
                             ["--json"], ["--compose"], ["--non-interactive"], ["other request"]):
                with self.subTest(conflict=conflict), self.assertRaises(Blocked):
                    launch(["feature", "--resume", self.key, *conflict], self.root)
            with self.assertRaises(Blocked):
                launch(["feature", "--resume", "../other"], self.root)
        self.assertFalse((self.root / ".verrun/local/tasks").exists())
        self.assertTrue((self.root / ".verrun/local/features" / self.key / "receipt.json").is_file())
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.start)

    def test_named_branch_is_confirmed_once_and_kept_on_resume(self):
        self.args.feature_name = "Øk søkerens innsyn i Ålesund"
        git(self.root, "branch", "verrun/ok-sokerens-innsyn-i-alesund")
        self.assertEqual(self.launch(), 2)
        slug = "ok-sokerens-innsyn-i-alesund-012345"
        self.assertIn(self.args.feature_name, self.prompts[0])
        self.assertIn("verrun/" + slug, self.prompts[0])
        self.args.resume, self.doc = slug, None
        self.assertEqual(self.launch(), 2)
        self.assertIn("verrun/" + slug, self.prompts[1])
        self.assertEqual(private.unfinished(self.root), [self.key])
        git(self.root, "branch", "verrun/" + slug)
        with self.assertRaisesRegex(Blocked, "already exists"):
            self.launch()
        self.assertEqual(private.unfinished(self.root), [])

    def test_resume_confirms_renamed_title_but_preserves_the_original_destination(self):
        from verrun import main as app
        from verrun.features import receipts
        self.args.feature_name = "Opprinnelig navn"
        self.assertEqual(self.launch(), 2)
        local = self.root / ".verrun/local"
        before = receipts.read(local, self.key)
        self.assertEqual(app.main(["rename", self.key, "Bedre saksoversikt"], self.root), 0)
        self.args, self.doc = SimpleNamespace(resume="Bedre saksoversikt"), None
        self.assertEqual(self.launch(), 2)
        self.assertIn("Bedre saksoversikt", self.prompts[1])
        self.assertNotIn("Opprinnelig navn", self.prompts[1])
        self.assertIn("verrun/opprinnelig-navn", self.prompts[1])
        after = receipts.read(local, self.key)
        self.assertEqual(after["title"], "Bedre saksoversikt")
        for field in ("id", "pin", "start", "slug"):
            self.assertEqual(after[field], before[field])

    def test_denial_or_malformed_plan_creates_no_work_or_clone(self):
        with self.assertRaisesRegex(Blocked, "Declined"):
            runner.run(self.root, self.cfg, self.args, "", self.doc, command=self.stop, ask=lambda _: "")
        self.part["test_files"] = []
        with self.assertRaises(Blocked):
            self.launch()
        self.assertFalse(self.commands)
        self.assertFalse((self.home / ".local").exists())

    def test_workflow_and_minimum_proof_are_visible_before_the_private_build(self):
        from verrun.features.confirmation import confirm
        self.cfg["verrun"].update(preferred_pipeline="fast", ask_at=["final"])
        confirm(self.answer, self.cfg, self.key, [self.part], None, kind="feature")
        self.assertIn("Workflow preference: fast", self.prompts[0])
        self.assertIn("scheduled owner approvals per part: final", self.prompts[0])
        self.assertIn("Minimum proof: GREEN for every part", self.prompts[0])
        removed = {**self.part, "id": "F018", "deletes": ["src/old.py"]}
        confirm(self.answer, self.cfg, self.key, [self.part, removed], None, kind="refactor")
        self.assertIn("Minimum proof: GREEN for F017", self.prompts[1])
        self.assertIn("Minimum proof: PRESERVE for F018", self.prompts[1])
        self.assertEqual(self.commands, [])

    def test_owner_consent_is_transient_and_resume_checks_the_external_pin(self):
        self.assertEqual(self.launch(), 2)
        self.assertIn("model calls per part", self.prompts[0])
        self.assertIn("tests/test_new.py", self.prompts[0])
        argv, target, kwargs = self.commands[0]
        self.assertEqual(argv[:3], ["run-all", "--isolated", "--integrate"])
        self.assertEqual(argv[4:], ["--subscription-only", "--authorize-claude"])
        self.assertNotIn("--authorize-claude", kwargs["typed"])
        self.assertIn("feature --resume verrun/add-another-operation", self.output.getvalue())
        self.assertIn("feature --resume " + self.key, kwargs["typed"])
        order = target / ".verrun/local/batch/order.json"
        stored = json.loads(order.read_text())
        self.assertIsNone(stored["acceptance"])
        self.assertEqual(stored["parts"][0]["specification"]["report"], "# F001 Test\n\nOriginal F017.")
        self.assertNotIn("consent", order.read_text())
        self.assertNotIn("authorized", (target / self.local).read_text())
        self.args.resume, self.doc = self.key, None
        personal = self.root / self.local
        personal.write_text(personal.read_text().replace(" = true", " = false"))
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        self.assertEqual(self.launch(), 2)
        self.assertEqual(self.commands[-1][0], argv[:4])
        (target / self.local).write_text((target / self.local).read_text() + "\n# changed\n")
        with self.assertRaisesRegex(Blocked, "settings changed"):
            self.launch()
        order.write_text(order.read_text() + " ")
        from hashlib import sha256
        (order.parent / "pin.json").write_text(json.dumps(sha256(order.read_bytes()).hexdigest()))
        with self.assertRaisesRegex(Blocked, "pin"):
            self.launch()
        self.assertEqual(len(self.commands), 2)

    def test_owner_check_cannot_be_removed_or_replaced_on_resume(self):
        self.args.acceptance = "acceptance.py"
        self.assertEqual(self.launch(), 2)
        self.assertIn("acceptance.py", self.prompts[0])
        self.args.resume, self.doc = self.key, None
        with self.assertRaisesRegex(Blocked, "already identifies"):
            self.launch()
        self.args.acceptance = None
        (self.commands[0][1] / "acceptance.py").write_text("raise SystemExit(1)\n")
        with self.assertRaises(Blocked):
            self.launch()
        self.assertEqual(len(self.commands), 1)

    def test_60_file_plan_uses_one_terminal_confirmation_and_one_pinned_queue(self):
        parts = []
        for i in range(6):
            parts.append({**self.part, "id": f"F{i+1:03}", "title": f"Module {i}",
                          "implementation_files": [f"src/part{i}_{j}.py" for j in range(9)],
                          "test_files": [f"tests/test_part{i}.py"]})
        self.doc["parts"] = parts
        self.assertEqual(self.launch(), 2)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(len(self.commands), 1)
        argv, target, _ = self.commands[0]
        self.assertEqual(runner._integration(target, argv[3]).preview()["remaining"], [p["id"] for p in parts])
        self.assertFalse((self.root / ".verrun/local/tasks").exists())
        self.assertTrue((self.root / ".verrun/local/features" / self.key / "receipt.json").is_file())

    def test_control_characters_in_a_supplied_spec_do_not_reach_the_order(self):
        self.specs["F017"]["report"] += "\x03"
        with self.assertRaises(Blocked):
            self.launch()
        self.assertFalse(self.commands)
        self.assertFalse(any(self.home.rglob("order.json")))

    def test_real_queue_preserves_work_after_red_build_and_checks_again_before_return(self):
        from verrun import check, delivery, main as app
        from verrun.cli_commands import batch_order, batch_run
        from verrun.core import State

        tips = {}
        builds = []

        def complete(root, cfg, key, typed, flags, part):
            self.assertEqual(flags, ["--subscription-only", "--authorize-claude"])
            branch = git(root, "branch", "--show-current")
            git(root, "switch", "-qc", "verrun/" + key)
            edits = {"src/new.py": "answer = 42\n", "tests/test_new.py": "assert 42 == 42\n"}
            for path, text in edits.items():
                (root / path).write_text(text)
            tips[key] = commit(root)
            git(root, "switch", "-q", branch)
            state = State(root / ".verrun/local" / key, cfg["tasks"][key])
            state.data.update(stage="COMPLETED", edits=edits, baseline={"commit": self.start, "manifest": {}})
            state.save()
            return 0

        def build(root, *args, **kwargs):
            builds.append(git(root, "rev-parse", "HEAD"))
            return {"passed": len(builds) == 2, "verification_coverage": {"status": "VERIFIED"}}

        # Each part's isolated model run and proof have their own tests. Use the real queue, Git journal,
        # integrated-check CLI and tree comparison. Only the second full build succeeds.
        self.enterContext(patch.object(app, "unattended_execution_available", return_value=True))
        isolated = self.enterContext(patch.object(batch_run.BatchRunner, "_isolated_part", side_effect=complete))
        self.enterContext(patch.object(batch_order, "prove",
                                      side_effect=lambda r, l, cfg, part, base: tips[part["id"]]))
        self.enterContext(patch.object(delivery, "verified_delivery", side_effect=lambda flow: tips[flow.task["id"]]))
        self.enterContext(patch.object(check, "run", side_effect=build))
        self.assertEqual(self.launch(app.main), 1, self.output.getvalue())
        self.assertEqual(git(self.root, "branch", "--format=%(refname:short)"), "main")
        self.args.resume, self.doc = self.key, None
        self.assertEqual(self.launch(app.main), 0, self.output.getvalue())
        self.assertEqual(isolated.call_count, 1)
        self.assertEqual(builds, [tips["F001"]] * 2)
        self.assertEqual(git(self.root, "rev-parse", "verrun/add-another-operation"), tips["F001"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.start)


class ManagedLearningTest(Fixture):
    def test_corrected_green_teaches_the_next_private_developer_only_the_fixed_tip(self):
        from verrun import experience, main as app, providers
        from verrun.build_execution import LocalExecution
        from verrun.intake import HEADINGS
        from verrun.verification import isolated_java

        settings = self.root / self.local
        settings.write_text(settings.read_text().replace("lessons = false", "lessons = true"))
        git(self.root, "config", "user.name", "Test")
        git(self.root, "config", "user.email", "owner@example.invalid")
        source, test = "src/step.py", "tests/test_step.py"
        plan = self.home / "plan.json"
        calls, prompts = [], []
        diagnostic = "private first build diagnostic"

        def build(argv, cwd, *, label, **kwargs):
            # Simulate the project command, leaving report parsing and verification to Verrun.
            if label.startswith("DIFF-"):
                return providers.ProcessResult(argv, 0, 0.01, "", "")
            self.assertIn(label, ("UNITTEST", "UNITTEST-BASELINE"))
            extra = (cwd / test).exists()
            failed = extra and (cwd / source).read_text() == "value = 0\n"
            failure = f'<failure type="AssertionError" message="{diagnostic}"/>' if failed else ""
            case = f'<testcase classname="test_step.StepTest" name="test_value">{failure}</testcase>' if extra else ""
            report = cwd / "build/tests.xml"
            report.parent.mkdir(exist_ok=True)
            report.write_text(f'<testsuite name="suite" tests="{1 + extra}" failures="{int(failed)}" errors="0" skipped="0">'
                              f'<testcase classname="test_calc.CalcTest" name="test_double"/>{case}</testsuite>')
            return providers.ProcessResult(argv, int(failed), 0.01, "", diagnostic if failed else "")

        def invoke(role, model, prompt, cwd, schema):
            _, key, _, stage, _ = prompt.split(maxsplit=4)
            calls.append(stage)
            data = dict(task_id=key, stage=stage, verdict="DELIVERED", changes=[], report="Synthetic report.")
            if stage == "refine":
                data["report"] = f"# {key} · {title}\n\n" + "\n".join(f"## {h}\n\nScope.\n" for h in HEADINGS)
                data["refinement"] = dict(outcome="ready", risk="low", pipeline="fast", verification="green",
                                          title=title, paths=["src/calc.py"], test_files=[test],
                                          implementation_files=[source], findings=["src/calc.py exists"],
                                          red_suite=None, test_updates=[])
            elif stage == "tests":
                after = ("import unittest\nfrom step import value\n\nclass StepTest(unittest.TestCase):\n"
                         f"    def test_value(self):\n        self.assertEqual(value, {number})\n")
                data["changes"] = [dict(path=test, before="", after=after)]
            elif stage in ("implement", "correct"):
                self.assertEqual(role, "developer")
                prompts.append(prompt)
                before = "value = 0\n" if stage == "correct" else ""
                value = 0 if stage == "implement" and number == 1 else number
                data["changes"] = [dict(path=source, before=before, after=f"value = {value}\n")]
            else:
                self.assertEqual(stage, "final-review")
                data.update(verdict="APPROVED", test_changes_required=False)
            if "previous_findings" in json.loads(schema.read_text())["required"]:
                data["previous_findings"] = []
            return providers.AgentResult(providers.ProcessResult(["fake"], 0, 0.01, "", ""), data,
                                         model["model"], {}, "fake-session")

        with (patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False),
              patch.object(app, "terminal_answer", return_value="yes"),
              patch.object(isolated_java, "needs_local_builds", return_value=True),
              patch.object(LocalExecution, "run", side_effect=build),
              patch.object(providers, "executable_for", side_effect=AssertionError("real provider")),
              patch.object(Providers, "ready", return_value="synthetic provider"),
              patch.object(Providers, "invoke", side_effect=invoke), redirect_stdout(StringIO()) as out):
            for number in (1, 2):
                title = f"Step {number}"
                part = dict(id="F001", title=title, requirements=["R1"], dependencies=[], requires_source=[],
                            implementation_files=[source], test_files=[test])
                plan.write_text(json.dumps(dict(version=1, requirements=["R1"], parts=[part])))
                code = app.main(["feature", str(plan), "--auto", "--name", title], self.root)
                self.assertEqual(code, 0, out.getvalue())
                self.assertEqual(git(self.root, "show", f"verrun/step-{number}:{source}"), f"value = {number}")

        self.assertEqual(calls, ["refine", "tests", "implement", "correct", "final-review",
                                 "refine", "tests", "implement", "final-review"])
        label, advice, _ = experience.TIPS["green_failure"]
        self.assertNotIn(advice, prompts[0])
        self.assertIn(diagnostic, prompts[1])
        self.assertIn(f"- {label}: {advice}", prompts[2])
        self.assertNotIn(diagnostic, prompts[2])
        self.assertNotIn(diagnostic, (self.root / experience.STORE_PATH).read_text())


class FeatureReceiptTest(Fixture):
    def setUp(self):
        super().setUp()
        from verrun import check, delivery, main as app
        from verrun.cli_commands import batch_order, batch_run

        self.app = app
        self.tips = {}
        self.store = self.root / ".verrun/local/features" / self.key
        self.args = SimpleNamespace(kind="refactor", description="# Separate public APIs\nKeep behavior.",
                                    composition_runs=[{"stage": "compose", "usage": {"input_tokens": 7},
                                                       "role": "refiner", "provider": "local"}])
        self.doc = {"version": 1, "requirements": ["R1", "R2"], "parts": [
            {"id": key, "title": "Create " + key, "requirements": [req], "dependencies": deps,
             "requires_source": [], "implementation_files": [f"src/new{i}.py"],
             "test_files": [f"tests/test_new{i}.py"]}
            for i, (key, req, deps) in enumerate([("F001", "R1", []), ("F002", "R2", ["F001"])])]}
        self.enterContext(patch.object(runner, "uuid4", return_value=SimpleNamespace(hex=self.key[8:])))
        self.enterContext(patch.object(app, "unattended_execution_available", return_value=True))
        self.enterContext(patch.object(batch_run.BatchRunner, "_isolated_part", side_effect=self.complete))
        self.enterContext(patch.object(batch_order, "prove",
                                      side_effect=lambda r, l, cfg, part, base: self.tips[part["id"]]))
        self.enterContext(patch.object(delivery, "verified_delivery", side_effect=lambda flow: self.tips[flow.task["id"]]))
        self.build = self.enterContext(patch.object(check, "run", return_value={
            "passed": True, "verification_coverage": {"status": "VERIFIED"}}))

    def complete(self, root, cfg, key, typed, flags, part):
        from verrun.core import State
        from verrun.features import receipts

        if key == "F002" and not self.store.is_symlink():
            progress = receipts.read(self.root / ".verrun/local", self.key)
            self.assertEqual((progress["integrated"], progress["stage"]), (1, "RUNNING"))
        self.assertNotIn(key, self.tips)
        branch = git(root, "branch", "--show-current")
        base = git(root, "rev-parse", "HEAD")
        git(root, "switch", "-qc", "verrun/" + key)
        edits = {name: "answer = 42\n" for name in part["implementation_files"] + part["test_files"]}
        for name, value in edits.items():
            (root / name).write_text(value)
        self.tips[key] = commit(root)
        git(root, "switch", "-q", branch)
        state = State(root / ".verrun/local" / key, cfg["tasks"][key])
        state.data.update(stage="COMPLETED", edits=edits, baseline={"commit": base, "manifest": {}},
                          runs=[{"stage": step, "provider": "local", "role": "developer", "prompt": "private prompt",
                                 "usage": {"input_tokens": 5}} for step in ("plan", "implement", "review")])
        if key == "F001":
            state.data["correction_history"] = [{"reason_code": "green_failure", "message": "raw previous failure"}]
        state.save()
        (state.directory / "SUMMARY.md").write_text("Proof for " + key + "\nAuthorization: Bearer abcdef1234567890\n")
        return 0

    def launch(self, resume=False):
        if resume:
            self.args = SimpleNamespace(resume=self.key)
        with redirect_stdout(StringIO()):
            return runner.run(self.root, self.cfg, self.args, "request", None if resume else self.doc,
                              command=self.app.main, ask=lambda _: "yes")

    def output(self, *args):
        with redirect_stdout(StringIO()) as stream:
            self.assertEqual(self.app.main(list(args), self.root), 0)
        return stream.getvalue()

    def data(self, *args):
        return json.loads(self.output(*args, "--json"))

    def test_one_local_delivery_with_both_documents_and_all_calls_after_resume(self):
        self.args.description = "Add export " + "a" * 128 + " and more text across all modules\nKeep behavior."
        self.build.return_value["passed"] = False
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.data("status", self.key)["tasks"][0]["stage"], "PAUSED")
        self.assertIn("feature --resume verrun/add-export", self.output("status"))
        self.assertFalse((self.store / "REPORT.md").exists())
        self.build.return_value["passed"] = True
        self.assertEqual(self.launch(resume=True), 0)
        with self.assertRaisesRegex(Blocked, "already exists"):
            self.launch(resume=True)
        shutil.rmtree(private.location(self.root, self.key))
        task, = self.data("list")["tasks"]
        self.assertEqual(task["title"], "Add export " + "a" * 128)
        self.assertEqual((task["stage"], task["kind"], task["calls"]), ("COMPLETED", "refactor", 7))
        self.assertEqual(self.data("status")["tasks"], [task])
        self.assertIn(self.key, self.output("list"))
        self.assertIn("2/2 parts", self.output("status", self.key))
        report = self.data("report", self.key)
        self.assertEqual((report["integrated"], report["resumes"], report["composition_calls"]), (2, 1, 1))
        self.assertEqual(report["slug"], "add-export")
        self.assertEqual(report["tip"], git(self.root, "rev-parse", "verrun/add-export"))
        self.assertEqual([p["commit"] for p in report["parts"]], list(self.tips.values()))
        self.assertEqual(report["parts"][1]["dependencies"], ["F001"])
        self.assertNotIn("private prompt", json.dumps(report))
        self.assertIn("Keep behavior.", (self.store / "REQUEST.txt").read_text())
        for key in self.tips:
            summary = (self.store / key / "Summary.txt").read_text()
            self.assertIn("Proof for " + key, summary)
            self.assertNotIn("abcdef1234567890", summary)
            self.assertIn(key, self.output("show", self.key))
            self.assertIn(key + "/Specification.txt", (self.store / "REPORT.md").read_text())
        stats = self.data("report", "--stats", "--last", "1")
        self.assertEqual((stats["tasks"]["total"], stats["tasks"]["completed"], stats["calls"]["total"]), (1, 1, 7))
        self.assertEqual(stats["tokens"]["total"]["input"], 37)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertFalse((self.root / ".verrun/local/experience.json").exists())

    def test_only_returned_work_teaches_the_original_checkout_and_the_next_private_order(self):
        from verrun import experience

        settings = self.root / self.local
        settings.write_text(settings.read_text().replace("lessons = false", "lessons = true"))
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        memory = self.root / experience.STORE_PATH
        self.build.return_value["passed"] = False
        self.assertEqual(self.launch(), 1)
        self.assertFalse(memory.exists())
        self.build.return_value["passed"] = True
        self.assertEqual(self.launch(resume=True), 0)
        self.assertNotIn("raw previous failure", memory.read_text())
        report = self.data("report", self.key)
        self.assertEqual(report["parts"][0]["experience"], ["green_failure"])
        self.assertEqual(report["changed_files"], 4)
        owner = SimpleNamespace(root=self.root, cfg=self.cfg, task={"id": "F099"},
                                data={"refinement": {"implementation_files": ["src/new0.py"]}})
        experience.pin(owner)
        self.assertIn(experience.TIPS["green_failure"][0], experience.context(owner, "developer"))
        self.assertFalse((self.root / ".verrun/lessons.toml").exists())
        following = "feature-aaaaaaaabbbb"
        args = SimpleNamespace(kind="feature", feature_id=following)
        with redirect_stdout(StringIO()):
            runner.run(self.root, self.cfg, args, "request", self.doc,
                       command=lambda *a, **kw: 2, ask=lambda _: "yes")
        clone = private.location(self.root, following)
        self.assertEqual(json.loads((clone / experience.STORE_PATH).read_text()), json.loads(memory.read_text()))
        memory.unlink()
        self.assertIn(experience.TIPS["green_failure"][0], experience.context(owner, "developer"))

    def test_branch_collision_does_not_emit_success_and_corrupt_receipt_is_not_trusted(self):
        git(self.root, "branch", "verrun/" + self.key)
        with self.assertRaises(Blocked):
            self.launch()
        self.assertEqual(self.tips, {})
        self.assertFalse((self.store / "REPORT.md").exists())
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store / "receipt.json").write_text('{"receipt":{"stage":"COMPLETED"},"digest":"fake"}')
        self.assertEqual(self.data("list")["tasks"], [])
        self.assertEqual(len(self.data("report", "--stats")["unreadable"]), 1)
        with self.assertRaises(Blocked):
            self.output("report", self.key)

    def test_no_completed_report_on_failed_return_even_after_integrated_green(self):
        with patch.object(private, "publish", side_effect=Blocked("branch changed")), self.assertRaises(Blocked):
            self.launch()
        self.assertEqual(len(self.tips), 2)
        self.assertEqual(self.data("report", self.key)["stage"], "PAUSED")
        self.assertFalse((self.store / "REPORT.md").exists())

    def test_unsafe_receipt_path_never_follows_a_link_or_retries_a_delivered_order(self):
        outside = self.home / "outside"
        outside.mkdir()
        self.store.parent.mkdir(parents=True)
        self.store.symlink_to(outside)
        self.assertEqual(self.launch(), 0)
        self.assertFalse(list(outside.iterdir()))
        self.assertEqual(git(self.root, "rev-parse", "verrun/separate-public-apis"), self.tips["F002"])
