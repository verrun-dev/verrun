"""Feature triage must never invoke a live provider or spend a call to size a small task."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import features
from verrun.core import Blocked, load_config
from verrun.features import composer, funnel
from verrun.providers import AgentResult, ProcessFailure, ProcessResult, Providers


class TriageTest(unittest.TestCase):
    def test_short_requests_and_single_module_changes_stay_on_the_existing_path(self):
        for request in ("Log HTTP results", "Add 3 files", "Update 15 files", "New Kotlin method on module x",
                        "Flytt autorisasjonen til httpkt-core, behold POM-filene", "Update 60 lines in src/one.py",
                        "Review " + "src/one.py " * 25):
            with self.subTest(request=request):
                self.assertFalse(funnel.needs_plan(request))

    def test_explicit_module_work_and_large_file_sets_need_a_plan(self):
        for request in ("Add 16 files", "Build a 60-file feature", "Refaktorering på tvers av de seks Maven-modulene",
                        "Support multiple JVM modules", "Create a new Maven module", "Lag ny modul",
                        "Refactor across the modules", "A multi-module change",
                        "\n".join(f"- src/part{i}.kt" for i in range(16))):
            with self.subTest(request=request):
                self.assertTrue(funnel.needs_plan(request))


class ComposeTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(self.home)))
        self.ready = self.enterContext(patch.object(Providers, "ready", return_value="fake"))
        self.invoke = self.enterContext(patch.object(Providers, "invoke", side_effect=self.answer))
        self.root = self.home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        for cmd in (["init", "-qb", "main"], ["add", "-A"],
                    ["-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]):
            subprocess.check_call(["git", *cmd], cwd=self.root)
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        self.local = self.root / ".verrun/local"
        self.args = SimpleNamespace(kind="feature", description="Create a new Maven module", subscription_only=True)
        self.ask = Mock(return_value="yes")
        self.composer = Mock()
        self.composer.compose.side_effect = self.compose
        self.runner = Mock()
        self.runner.run.return_value = 2
        self.enterContext(patch.object(features, "composer", self.composer, create=True))
        self.enterContext(patch.object(features, "runner", self.runner, create=True))

    def run_feature(self):
        return funnel.try_run(self.root, self.cfg, self.local, self.args, "feature request", command=None, ask=self.ask)

    def test_explicit_incomplete_tools_block_only_a_certain_private_build_before_composition(self):
        from verrun.verification import isolated_java
        tools = self.home / "tools"
        tools.mkdir()
        self.cfg["quality"]["java_versions"] = [21]
        self.args.description = "## Milestone 1: Read\n## Milestone 2: Show\nDepends on milestone 1."
        with patch.dict(os.environ, {isolated_java.VARIABLE: str(tools)}):
            with self.assertRaisesRegex(Blocked, "Missing safe jdk-21"):
                self.run_feature()
            self.ask.assert_not_called()
            self.composer.compose.assert_not_called()
            self.args.description = "Create a new module"
            self.ask.return_value = ""
            with self.assertRaisesRegex(Blocked, "Declined"):
                self.run_feature()
            self.ask.assert_called_once()
        self.invoke.assert_not_called()

    def test_isolated_testcontainers_warning_is_advisory_and_does_not_scan_the_cache(self):
        from verrun.verification import isolated_java
        self.args.kind = "refactor"
        self.args.description = "## Milestone 1: Read\n## Milestone 2: Show\nDepends on milestone 1."
        self.cfg["quality"]["java_versions"] = [21]
        self.cfg["workspace"]["files"].append("pom.xml")
        (self.root / "pom.xml").write_text("<project><dependencies><dependency><groupId>org.testcontainers</groupId>"
                                          "<artifactId>postgresql</artifactId></dependency></dependencies></project>")
        subprocess.check_call(["git", "add", "pom.xml"], cwd=self.root)
        subprocess.check_call(["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                               "commit", "-qm", "fixture"], cwd=self.root)
        tools = self.home / "tools"
        jdk = tools / "jdk-21"
        (jdk / "bin").mkdir(parents=True)
        (jdk / "release").write_text('JAVA_VERSION="21.0.7"\n')
        for command in ("java", "javac"):
            path = jdk / "bin" / command
            path.touch(mode=0o700)
        with patch.dict(os.environ, {isolated_java.VARIABLE: str(tools)}), \
                patch.object(isolated_java, "_snapshot", side_effect=AssertionError("full scan")):
            self.assertEqual(self.run_feature(), 2)
        self.ask.assert_called_once()
        self.assertIn("Testcontainers", self.ask.call_args.args[0])
        self.assertIn("Docker socket", self.ask.call_args.args[0])
        self.invoke.assert_called_once()

    def test_name_and_explicit_preserve_are_visible_before_planning_permission(self):
        self.args.kind = "refactor"
        self.args.feature_name = "Lesemodell med bevaring"
        self.args.description = "Refactor across the modules with PRESERVE verification."
        self.ask.return_value = ""
        with self.assertRaisesRegex(Blocked, "Declined"):
            self.run_feature()
        prompt = self.ask.call_args.args[0]
        self.assertIn("Lesemodell med bevaring", prompt)
        self.assertIn("PRESERVE", prompt)
        self.assertIn("3 calls", prompt)
        self.invoke.assert_not_called()
        self.runner.run.assert_not_called()

    def answer(self, role, model, prompt, work, schema):
        self.assertEqual(role, "refiner")
        self.assertTrue((work / "src/calc.py").is_file())
        self.assertFalse((work / ".git").exists())
        self.assertFalse((work / "src/private.py").exists())
        self.assertTrue((work.parent / "result.json").exists())
        self.assertEqual(json.loads(schema.read_text())["required"], ["report", "composition"])
        self.assertIn("composition", prompt)
        proc = ProcessResult(["fake"], 0, 0.01, "", "")
        return AgentResult(proc, {"report": "proposed", "composition": {"parts": []}}, model["model"], {}, "fake")

    def compose(self, root, cfg, request, *, ask, check, kind, managed):
        self.assertEqual(request, self.args.description)
        first = ask("propose", {"type": "object"})
        self.assertEqual(first, {"parts": []})
        report = "# F001: Add operation\n\n## Problem\nA new operation is required."
        part = {"id": "F001", "title": "Add operation", "implementation_files": ["src/operation.py"],
                "test_files": ["tests/test_operation.py"], "description": report}
        first["parts"].append(part)
        return SimpleNamespace(kind="plan", document=first, calls=1, specs={"F001": report},
                               details={"F001": {"title": part["title"], "risk": "normal", "verification": "green"}})

    def test_feature_keyword_routes_the_file_or_explicit_compose_before_registration(self):
        from verrun import main as app
        spec = self.root / "SPEC.md"
        spec.write_text(self.args.description)
        with patch.object(app, "terminal_answer", self.ask), patch.object(app, "at_terminal", return_value=True), \
                patch.object(app.ui, "in_ci", return_value=False):
            self.assertEqual(app.main(["feature", str(spec), "--subscription-only"], self.root), 2)
            self.assertEqual(self.runner.run.call_args.args[2].kind, "feature")
            self.args.description = "Tidy the interface"
            self.assertEqual(app.main(["feature", "--compose", "--kind", "refactor", self.args.description,
                                       "--subscription-only"], self.root), 2)
            self.assertEqual(self.runner.run.call_args.args[2].kind, "refactor")
        self.assertEqual(self.invoke.call_count, 2)
        self.assertFalse((self.local / "tasks").exists())

    def test_small_goes_straight_to_the_existing_cli_without_reading_setup(self):
        self.args.description = "Make the total visible"
        self.args.subscription_only = False
        self.assertIsNone(self.run_feature())
        self.ready.assert_not_called()
        self.composer.compose.assert_not_called()
        self.ask.assert_not_called()
        self.assertFalse(self.local.exists())

    def test_explicit_compose_registers_one_call_in_private_state_and_forwards_the_plan(self):
        self.args.description = "Make the total visible"
        self.args.compose = True
        (self.root / "src/private.py").write_text("private = True\n")
        self.assertEqual(self.run_feature(), 2)
        self.assertEqual(self.ask.call_count, 1)
        self.assertIn("3 calls", self.ask.call_args.args[0])
        part = self.runner.run.call_args.args[4]["parts"][0]
        proposal = self.runner.run.call_args.kwargs["specs"]["F001"]
        self.assertEqual(proposal["report"], part["description"].replace("F001:", "F001"))
        self.assertEqual(proposal["refinement"]["implementation_files"], part["implementation_files"])
        self.assertEqual(proposal["refinement"]["risk"], "normal")
        self.assertEqual(proposal["refinement"]["pipeline"], self.cfg["default_pipeline"])
        self.assertEqual(proposal["refinement"]["findings"], [])
        files = list(self.local.glob("features/*/result.json"))
        self.assertEqual(len(files), 1)
        result = json.loads(files[0].read_text())
        self.assertEqual(result["stage"], "compose")
        request = self.runner.run.call_args.args[2]
        self.assertEqual(request.feature_id, result["feature_id"])
        self.assertEqual([c["stage"] for c in request.composition_runs], ["compose"])
        self.assertNotIn("command", request.composition_runs[0])
        self.assertNotIn("unfinished", result)
        self.assertFalse((files[0].parent / "snapshot").exists())

    def test_composer_can_return_to_the_original_request(self):
        self.composer.compose.return_value = SimpleNamespace(kind="single", calls=0, document={"parts": [{}]})
        self.composer.compose.side_effect = None
        self.assertIsNone(self.run_feature())
        self.runner.run.assert_not_called()
        self.invoke.assert_not_called()

    def test_repair_an_implicit_sixteenth_file_before_creating_the_clone(self):
        config = self.root / ".verrun/verrun.toml"
        config.write_text(config.read_text().replace('["README.md"', '["CHANGELOG.md", "README.md"'))
        (self.root / "CHANGELOG.md").write_text("## Unreleased\n")
        for cmd in (["add", "-A"],
                    ["-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "note"]):
            subprocess.check_call(["git", *cmd], cwd=self.root)
        self.cfg = load_config(config)
        self.args.description = "Add the 15 files across all modules"

        def part(title, start, stop):
            return {"title": title, "requirements": ["R1"], "depends_on": [],
                    "implementation_files": [f"src/item{i}.py" for i in range(start, stop)],
                    "test_files": ["tests/test_items.py"], "deletes": [], "risk": "normal",
                    "problem": "Missing items", "current": "None", "desired": "Add all items",
                    "constraints": "Keep the API", "out_of_scope": "None",
                    "criteria": [{"result": "Items exist", "evidence": "tests/test_items.py"}]}

        def respond(role, model, prompt, work, schema):
            if self.invoke.call_count == 1:
                parts = [part("Add items", 0, 14)]
            else:
                self.assertIn("16 files", prompt)
                self.assertIn("automatic CHANGELOG.md", prompt)
                parts = [part("Add items", 0, 7), part("Add more items", 7, 14)]
            result = self.answer(role, model, prompt, work, schema)
            result.data["composition"] = {"requirements": [{"id": "R1", "text": "Add the items"}],
                                          "assumptions": [], "scaffold": None, "parts": parts}
            return result

        self.invoke.side_effect = respond
        with patch.object(features, "composer", composer):
            self.assertEqual(self.run_feature(), 2)
        self.assertEqual(self.invoke.call_count, 2)
        self.runner.run.assert_called_once()
        parts = self.runner.run.call_args.args[4]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(funnel._size(self.root, self.cfg, parts), 16)
        self.assertTrue(all(funnel._size(self.root, self.cfg, [p]) <= 15 for p in parts))

    def test_reject_unrepresentable_options_before_approval_or_billing(self):
        for name in ("max_calls", "no_check", "priority", "depends_on", "requires_source", "ask_at", "describe"):
            with self.subTest(name=name), patch.object(self.args, name, True, create=True):
                with self.assertRaisesRegex(Blocked, name.replace("_", "-")):
                    self.run_feature()
        self.ask.assert_not_called()
        self.ready.assert_not_called()

    def test_missing_account_authorization_decline_or_exhaustion_never_calls_provider(self):
        self.args.subscription_only = False
        with self.assertRaisesRegex(Blocked, "subscription"):
            self.run_feature()
        self.args.subscription_only = True
        role = self.cfg["roles"]["refiner"]
        with patch.dict(role, provider="claude"), self.assertRaisesRegex(Blocked, "Claude"):
            self.run_feature()
        with patch.object(funnel.model_call, "require_quota", side_effect=ProcessFailure("quota", "test")):
            with self.assertRaises(ProcessFailure):
                self.run_feature()
        self.ask.return_value = ""
        with self.assertRaisesRegex(Blocked, "Declined"):
            self.run_feature()
        self.ready.assert_not_called()
        self.invoke.assert_not_called()

    def test_budget_is_enforced_by_the_caller_even_if_composer_requests_more(self):
        def repeat(*args, ask, check, kind, managed):
            for _ in range(4):
                ask("retry", {"type": "object"})

        self.composer.compose.side_effect = repeat
        with self.assertRaisesRegex(Blocked, "call limit"):
            self.run_feature()
        self.assertEqual(self.invoke.call_count, 3)
        self.assertEqual(len(list(self.local.glob("features/*/result.json"))), 3)
        self.runner.run.assert_not_called()

    def test_source_or_configuration_drift_stops_before_a_call(self):
        def change(prompt):
            (self.root / ".verrun/verrun.local.toml").write_text("[verrun]\nlessons = false\n")
            return "yes"

        self.ask.side_effect = change
        with self.assertRaisesRegex(Blocked, "changed"):
            self.run_feature()
        self.invoke.assert_not_called()
        (self.root / "src/calc.py").write_text("mine = 1\n")
        with self.assertRaisesRegex(Blocked, "tracked changes"):
            self.run_feature()
        self.invoke.assert_not_called()

    def test_snapshot_writes_are_blocked_and_no_implementation_starts(self):
        def write(role, model, prompt, work, schema):
            (work / "unexpected").write_text("not allowed")
            return self.answer(role, model, prompt, work, schema)

        self.invoke.side_effect = write
        with self.assertRaisesRegex(Blocked, "read-only"):
            self.run_feature()
        self.assertFalse(any(self.local.rglob("snapshot")))
        self.runner.run.assert_not_called()
