"""Terminal behaviour and a synthetic four-module project. No real CLI, model or build."""

from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import check, initialize, onboarding, progress, ui


class Terminal(StringIO):
    def isatty(self):
        return True


class ProviderChoiceTest(unittest.TestCase):
    def choose(self, *answers):
        available = ["codex", "claude", "gemini"]
        cfg = {"providers": dict.fromkeys(available), "roles": {"architect": {"provider": "claude"}}}
        script, said = iter(answers), []
        selected = onboarding.ask_providers(cfg, available, lambda q: said.append(q) or next(script), said.append)
        return selected, "\n".join(said)

    def test_enter_all_and_yes_followed_by_a_selection(self):
        for answers in [("",), ("ALL",), ("*",), ("y", ""), (" Yes ", "all")]:
            with self.subTest(answers=answers):
                selected, text = self.choose(*answers)
                self.assertEqual(selected, ["codex", "claude", "gemini"])
                self.assertIn("Enter = all", text)
                self.assertEqual("Did you mean all signed-in providers" in text, len(answers) == 2)

    def test_priority_and_deduplication_survive_corrections(self):
        selected, text = self.choose("yes", "n", "cluade", "2, Codex 2,CLAUDE")
        self.assertEqual(selected, ["claude", "codex"])
        self.assertIn("Unknown provider 'cluade'", text)
        self.assertEqual(text.count("Providers to use"), 4)

    def test_unknown_names_and_empty_lists_stop_after_two_retries(self):
        selected, text = self.choose("0", ", ,", "codex,missing")
        self.assertIsNone(selected)
        self.assertEqual(text.count("Providers to use"), 3)
        self.assertIn("Too many invalid answers (3/3)", text)


class GradleOverviewTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.modules = ["api", "domain", "services", "storage"]
        self.put("settings.gradle.kts", 'include("api", "domain", "services", "storage")\n')
        self.put("build.gradle.kts")
        self.put("gradlew", "#!/bin/sh\nexit 1\n").chmod(0o755)
        self.put("gradle/wrapper/gradle-wrapper.jar")
        self.put("gradle/wrapper/gradle-wrapper.properties", "distributionUrl=x\n")
        self.put("README.md", "# Example\n\n```sh\n$ ./gradlew clean build\n```\n")
        self.put("AGENTS.md", "# Agents\n")
        self.put("api/src/main/resources/application.yml", "port: 8080\n")
        for module in self.modules:
            self.put(f"{module}/build.gradle.kts", 'plugins { java }\n')
            for i in range(12):
                self.put(f"{module}/src/main/java/demo/Item{i}.java")
            for i in range(2):
                self.put(f"{module}/src/test/java/demo/Item{i}Test.java")

    def put(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def proposal(self):
        found = initialize.propose(self.root, initialize.candidates(self.root),
                                   lambda name: (self.root / name).read_text(), initialize.tracked(self.root))
        self.assertIsInstance(found, dict, found)
        return found["text"]

    def test_kotlin_scripts_are_counted_separately_and_reports_load(self):
        found = initialize.discover(self.root)
        text = initialize.overview_text(found)
        self.assertIn("Languages: Java (56), Kotlin DSL build scripts (6)", text)
        self.assertIn("Tests: 8 files · api (2)", text)
        self.assertIn("Source: 48 files · api (12)", text)
        self.assertIn(f"Evidence read: {len(found['texts'])} files ·", text)
        self.assertNotIn("Item0Test.java", text)
        self.assertIn("Item0Test.java", initialize.evidence(found))
        proposal = self.proposal()
        self.assertEqual(proposal.count('reports."'), 4)
        data = tomllib.loads(proposal)
        self.assertEqual(data["classification"]["source_extensions"], [".java", ".yml"])
        self.assertEqual(list(data["quality"]["checks"][0]["reports"]), self.modules)
        initialize.load_config_text(proposal)
        self.put("services/src/main/kotlin/demo/Real.kt", "class Real\n")
        self.assertIn(("Kotlin", 1), initialize.discover(self.root)["languages"])
        self.assertIn(".kt", tomllib.loads(self.proposal())["classification"]["source_extensions"])

    def test_colours_are_terminal_only_and_never_reach_evidence_or_toml(self):
        found = initialize.discover(self.root)
        plain = initialize.evidence(found)
        # Keep the sandbox's Git executable when clearing the display settings.
        tools = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1"}
        for stream, env, colour in [(StringIO(), {}, False), (Terminal(), {}, True),
                                    (Terminal(), {"NO_COLOR": ""}, False), (Terminal(), {"TERM": "dumb"}, False)]:
            with self.subTest(env=env, tty=stream.isatty()), \
                    patch.dict(os.environ, {**tools, **env}, clear=True), redirect_stdout(stream):
                text = initialize.overview_text(found)
                self.assertEqual("\x1b" in text, colour)
                self.assertEqual(initialize.evidence(found), plain)
                self.assertNotIn("\x1b", self.proposal())
                command = ui.command("./gradlew clean build")
                self.assertIn(command + "\n      · " + ui.path("README.md"), text)
                if colour:
                    self.assertIn("    \x1b[1;36m./gradlew clean build\x1b[0m\n", text)
                    self.assertEqual(ui.path(".verrun/verrun.toml"),
                                     "\x1b[2m.verrun/\x1b[0m\x1b[1mverrun.toml\x1b[0m")
                else:
                    self.assertEqual(command, "    ./gradlew clean build")

    def test_check_starts_on_its_own_line_and_no_color_keeps_the_spinner_without_ansi(self):
        cfg = tomllib.loads(self.proposal())
        stream = Terminal()
        with redirect_stdout(stream), patch.dict(os.environ, {"NO_COLOR": "1"}):
            print(check.header(self.root, cfg))
            with progress.track("GRADLE") as line:
                line.note("Working", "[GRADLE] Working")
        text = stream.getvalue()
        self.assertIn("\n  Workspace build · GRADLE · 4 modules", text)
        self.assertIn("no model call\n\n", text)
        self.assertLess(text.index("Workspace build"), text.index("[GRADLE] Working"))
        self.assertNotIn("\x1b", text)
