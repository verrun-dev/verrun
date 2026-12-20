"""Validate generated projects and their proposed checks without running any build tools."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import venv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, onboarding, plugin_contract, proposal
from verrun.technologies import gradle, pytest


class StarterChecks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def project(self, module):
        own, files = module.starter("Words", "Count words.")
        plugin_contract.starter([list(own), files])
        self.assertEqual(set(own), set(files) - {"README.md", "AGENTS.md", ".gitignore"})
        self.assertIn("Count words.", files["AGENTS.md"])
        for name, text in files.items():
            self.write(name, text)
        return files

    def proposals(self, ignored=()):
        tracked = [path.relative_to(self.root).as_posix() for path in self.root.rglob("*") if path.is_file()]
        tracked = sorted(set(tracked) - set(ignored))
        names = [name for name in tracked if initialize.readable(name)]
        return proposal.propose_all(self.root, names, lambda name: initialize.text_of(
            self.root, name, initialize.LIMITS["document"]), tracked)

    def settings(self):
        found = self.proposals()
        self.assertIsInstance(found, list, found)
        item, = plugin_contract.proposals(found)
        return tomllib.loads(item["text"])

    def test_pytest_starter_selects_a_single_file_for_red_and_all_tests_for_green(self):
        files = self.project(pytest)
        self.assertIn("python3 -m pytest tests", files["README.md"])
        self.assertIn(".pytest_cache/", files[".gitignore"].splitlines())
        config = tomllib.loads(files["pyproject.toml"])
        self.assertEqual(config["tool"]["pytest"]["ini_options"]["pythonpath"], ["src"])
        settings = self.settings()
        self.assertIn("pyproject.toml", settings["workspace"]["files"])
        red = settings["quality"]["red"]
        self.assertEqual(red["selector_kind"], "file_path")
        self.assertEqual(red["argv"][-2:], ["--junitxml=build/red.xml", "{test_file}"])
        green, = settings["quality"]["checks"]
        self.assertEqual(green["argv"][:4], ["python3", "-B", "-m", "pytest"])
        self.assertEqual(green["argv"][-2:], ["--junitxml=build/tests.xml", "tests"])

    def doctor_settings(self):
        self.project(pytest)
        quality = dict(self.settings()["quality"], java_versions=[])
        return {"quality": quality, "verrun": {}, "pipelines": {}, "roles": {}, "providers": {"fake": {}}}

    def test_doctor_looks_for_the_module_in_the_selected_python_without_importing_it(self):
        cfg = self.doctor_settings()
        env = self.root / ".venv"
        venv.EnvBuilder(symlinks=True, with_pip=False).create(env)
        interpreter = str(env / "bin/python3")
        which = {"git": "/bin/git", "python3": interpreter}.get
        self.write("pytest.py", 'raise AssertionError("project code")\n')
        with patch.object(onboarding, "capabilities", return_value=("/fake/provider", "1.0")):
            missing = onboarding.survey(self.root, cfg, which)
            self.assertFalse(onboarding.ready(missing))
            self.assertIsNone(missing["build"]["python3 -m pytest"])
            self.assertIn("python3 -m pytest MISSING", onboarding.doctor_text(self.root, missing))
            site, = (env / "lib").glob("python*/site-packages")
            (site / "pytest.py").write_text('raise AssertionError("do not import the module")\n')
            found = onboarding.survey(self.root, cfg, which)
            self.assertTrue(onboarding.ready(found))
            self.assertEqual(found["build"]["python3 -m pytest"], interpreter)

    def test_doctor_probes_only_once_and_never_passes_project_arguments_to_python(self):
        cfg = self.doctor_settings()
        which = {"git": "/bin/git", "python3": "/opt/bin/python3"}.get
        with patch.object(onboarding, "capabilities", return_value=("/fake/provider", "1.0")), \
                patch.object(onboarding, "metadata", side_effect=onboarding.Blocked("timed out")) as probe:
            found = onboarding.survey(self.root, cfg, which)
        self.assertFalse(onboarding.ready(found))
        probe.assert_called_once()
        command, cwd = probe.call_args.args
        self.assertEqual(command[0], "/opt/bin/python3")
        self.assertIn("-I", command)
        self.assertIn("-c", command)
        self.assertNotIn("-m", command)
        self.assertNotIn("--junitxml=build/tests.xml", command)
        self.assertNotEqual(Path(cwd), self.root)

    def test_gradle_starter_uses_installed_gradle_and_java_17(self):
        files = self.project(gradle)
        self.assertIn("gradle test", files["README.md"])
        self.assertIn(".gradle/", files[".gitignore"].splitlines())
        self.assertIn("useJUnitPlatform()", files["build.gradle.kts"])
        settings = self.settings()
        self.assertTrue({"build.gradle.kts", "settings.gradle.kts"} <= set(settings["workspace"]["files"]))
        red = settings["quality"]["red"]
        green, = settings["quality"]["checks"]
        self.assertEqual(red["argv"][-3:], ["test", "--tests", "{suite}"])
        self.assertEqual(green["argv"][-2:], ["clean", "build"])
        for rule in (red, green):
            self.assertEqual(rule["argv"][0], "gradle")
            self.assertEqual(rule["java"], 17)
        self.assertEqual(red["reports"], green["reports"]["tests"])

    def test_gradle_starter_exception_requires_both_unchanged_scripts(self):
        files = self.project(gradle)
        for name in ("build.gradle.kts", "settings.gradle.kts"):
            with self.subTest(name=name):
                self.write(name, files[name] + "// changed\n")
                self.assertIn("without the Gradle wrapper", self.proposals())
                self.write(name, files[name])

    def test_gradle_starter_never_falls_back_to_installed_gradle_for_an_incomplete_wrapper(self):
        self.project(gradle)
        self.write("gradlew", "#!/bin/sh\n")
        self.assertIn("without the Gradle wrapper", self.proposals())
        self.assertIn("without the Gradle wrapper", self.proposals(ignored=["gradlew"]))
        self.write("gradle/wrapper/gradle-wrapper.properties", "distributionUrl=x\n")
        self.write("gradle/wrapper/gradle-wrapper.jar", "")
        self.assertIn("not executable", self.proposals())
        (self.root / "gradlew").chmod(0o755)
        quality = self.settings()["quality"]
        self.assertEqual(quality["red"]["argv"][0], "./gradlew")
        self.assertEqual(quality["checks"][0]["argv"][0], "./gradlew")


if __name__ == "__main__":
    unittest.main()
