"""What the configured commands need from the machine and the repository, found without a build."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import precheck, setup_check

NAMES = ["pom.xml", "mvnw", "shop/src/main/java/a/Shop.java", "db/changelog/master.xml"]


def config(**quality):
    base = {"checks": [{"name": "UNIT", "argv": ["./mvnw", "-q", "verify"], "java": 21},
                       {"name": "LINT", "argv": ["lintfake", "."]}],
            "red": {"argv": ["buildfake", "-pl", "{module}", "test"], "java": 17},
            "java_versions": [21, 17], "require_all_java_versions": True, "modules": ["shop"]}
    return {"quality": {**base, **quality}}


def found(cfg=None, names=NAMES, *, programs=("lintfake", "buildfake"), javas=(21, 17), modes=("mvnw",)):
    return setup_check.problems(Path("/nonexistent-root"), cfg or config(), names,
                                which=lambda program: f"/bin/{program}" if program in programs else None,
                                runtimes=lambda root, required, homes: {version: True for version in javas},
                                executable=lambda path: path in modes)


class Problems(unittest.TestCase):
    def test_a_complete_setup_has_no_problem(self):
        self.assertEqual(found(), [])

    def test_a_missing_program_names_the_program_and_every_command_that_starts_it(self):
        (problem,) = found(programs=("lintfake",))
        self.assertEqual(problem["missing"], "The program buildfake is not on PATH.")
        self.assertIn("[quality.red]", problem["needed"])
        self.assertIn("PATH", problem["looked"])
        self.assertIn("Install buildfake", problem["action"])
        cfg = config(runtime_programs=["nodefake"])
        (problem,) = found(cfg)
        self.assertIn("[quality] runtime_programs", problem["needed"])

    def test_a_wrapper_outside_the_selected_files_or_without_its_mode(self):
        (problem,) = found(names=[name for name in NAMES if name != "mvnw"])
        self.assertEqual(problem["missing"], "The script ./mvnw does not exist in this repository.")
        self.assertIn("[[quality.checks]] UNIT starts it", problem["needed"])
        (problem,) = found(modes=())
        self.assertEqual(problem["missing"], "The script ./mvnw is not executable.")
        self.assertIn("chmod +x mvnw", problem["action"])
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "mvnw").write_text("#!/bin/sh\n")
            (problem,) = setup_check.problems(Path(folder), config(), [name for name in NAMES if name != "mvnw"],
                                              which=lambda program: program, runtimes=lambda *_: {21: 1, 17: 1})
        self.assertIn("exists, but [workspace] does not select it or Git ignores it", problem["missing"])
        self.assertIn("Add mvnw to files in [workspace]", problem["action"])

    def test_a_jdk_that_only_the_red_command_names(self):
        (problem,) = found(javas=(21,))
        self.assertEqual(problem["missing"], "Java 17 is not installed.")
        self.assertEqual(problem["needed"], "[quality.red] run on Java 17")
        self.assertIn("[quality.jdk_homes]", problem["looked"])
        self.assertIn(".verrun/verrun.local.toml", problem["action"])
        # A project that allows a missing JDK has said so for its checks. Regression: the JDK of RED was
        # passed over with them, and RED starts on its JDK or stops the task ("RED needs Java 17").
        (problem,) = found(config(require_all_java_versions=False), javas=())
        self.assertEqual(problem["missing"], "Java 17 is not installed.")
        self.assertEqual(found(config(require_all_java_versions=False), javas=(17,)), [])
        plain = config(require_all_java_versions=False, red={"argv": ["buildfake", "test"]})
        self.assertEqual(found(plain, javas=()), [])

    def test_a_script_of_the_build_output_or_of_each_module_is_looked_for_where_it_is(self):
        # Regression: node_modules/.bin/vitest, which a prepare step installs, was said to be missing with the
        # advice to add it to [workspace], and {module}/gradlew was looked for under that name.
        tool = {"name": "UNIT", "argv": ["node_modules/.bin/vitest", "run"]}
        cfg = config(checks=[tool], red={"argv": ["node_modules/.bin/vitest", "run", "{test_file}"]},
                     build_directories=["node_modules"], java_versions=[],
                     prepare=[{"name": "install", "argv": ["lintfake", "ci"], "outputs": ["node_modules/"]}])
        self.assertEqual(found(cfg), [])
        wrapper = config(red={"argv": ["{module}/gradlew", "test"], "java": 17}, modules=["shop", "stock"])
        names = [*NAMES, "shop/gradlew", "stock/src/main/java/a/Stock.java"]
        (problem,) = found(wrapper, names, modes=("mvnw", "shop/gradlew"))
        self.assertEqual(problem["missing"], "The script stock/gradlew does not exist in this repository.")
        self.assertEqual(found(wrapper, [*names, "stock/gradlew"], modes=("mvnw", "shop/gradlew", "stock/gradlew")), [])

    def test_a_module_without_files_and_a_migration_master_that_is_not_listed(self):
        (problem,) = found(config(modules=["shop", "stock"]))
        self.assertEqual(problem["missing"], "The module folder stock holds no source file.")
        self.assertIn("prefixes in [workspace]", problem["action"])
        cfg = config(migrations=[{"locations": ["db/changelog/"], "master": "db/changelog/root.xml"}])
        (problem,) = found(cfg)
        self.assertIn("db/changelog/root.xml is not among the source files", problem["missing"])
        self.assertEqual(found(config(migrations=[{"locations": ["db/changelog/"], "master": NAMES[3]}])), [])

    def test_every_problem_says_what_why_where_and_what_to_do(self):
        problems = found(config(modules=["stock"]), names=["pom.xml"], programs=(), javas=())
        self.assertEqual(len(problems), 6)
        for problem in problems:
            self.assertEqual(set(problem), {"missing", "needed", "looked", "action"})
            self.assertTrue(all(problem.values()))
        text = "\n".join(setup_check.described(problems))
        self.assertEqual(text.count("  MISSING · "), 6)
        self.assertEqual(text.count("    Needed by: "), 6)
        self.assertEqual(text.count("    Looked in: "), 6)
        self.assertEqual(text.count("    Do: "), 6)


class Gate(unittest.TestCase):
    FAILED = {"passed": False, "seconds": 1.0, "source_problem": None, "stopped": None,
              "checks": [{"name": "LINT", "passed": False, "groups": []}]}

    def gate(self, problems, record=("none", "no record")):
        said = []
        cfg = {**config(), "workspace": {"files": [], "prefixes": []}}
        with patch.object(precheck.readiness, "read", return_value=record), \
                patch.object(precheck.check, "run", return_value=self.FAILED) as run, \
                patch.object(precheck.check, "check_lines", return_value=["  FAILED · LINT: could not start executable"]), \
                patch.object(precheck, "enumerate_source", return_value=(NAMES, [])), \
                patch.object(precheck.setup_check, "problems", return_value=problems) as looked:
            passed = precheck.gate(Path("/nonexistent-root"), cfg, None, None, {"kind": "bug"}, "F001", said.append)
        return passed, "\n".join(said), run, looked

    def test_a_failed_check_is_explained_by_what_the_setup_lacks(self):
        problems = found(programs=("buildfake",))
        passed, text, run, _ = self.gate(problems)
        self.assertFalse(passed)
        self.assertLess(text.index("could not start executable"), text.index("MISSING · The program lintfake is not on PATH."))
        self.assertLess(text.index("MISSING"), text.index("[VERRUN] BLOCKED · The project's checks fail before this change."))
        self.assertIn("Needed by: [[quality.checks]] LINT in .verrun/verrun.toml.", text)
        run.assert_called_once()

    def test_a_bare_readiness_pass_does_not_hide_a_new_build_failure(self):
        passed, text, run, looked = self.gate([], record=("current", {"passed": True}))
        self.assertFalse(passed)
        self.assertIn("BLOCKED", text)
        run.assert_called_once()
        looked.assert_called_once()

    def test_an_explanation_that_cannot_be_given_does_not_hide_the_failure(self):
        said = []
        cfg = {**config(), "workspace": {"files": [], "prefixes": []}}
        with patch.object(precheck.readiness, "read", return_value=("none", "")), \
                patch.object(precheck.check, "run", return_value=self.FAILED), \
                patch.object(precheck.check, "check_lines", return_value=["  FAILED · LINT"]), \
                patch.object(precheck, "enumerate_source", side_effect=OSError("synthetic")):
            self.assertFalse(precheck.gate(Path("/nonexistent-root"), cfg, None, None, {"kind": "bug"}, "F001", said.append))
        self.assertIn("FAILED · LINT", said[0])
        self.assertNotIn("MISSING", said[0])

    def test_checks_in_a_sandbox_are_not_judged_by_the_programs_and_jdks_of_this_shell(self):
        class Sandboxed:
            class execution:
                isolated = True

        cfg = {**config(), "workspace": {"files": [], "prefixes": []}}
        with patch.object(precheck, "enumerate_source", return_value=(NAMES, [])), \
                patch.object(precheck.setup_check.shutil, "which", return_value=None) as which, \
                patch("verrun.build_profiles.java_runtimes", return_value={}) as runtimes, \
                patch.object(precheck.setup_check.os, "access", return_value=True):
            self.assertEqual(precheck.setup_problems(Path("/nonexistent-root"), cfg, Sandboxed()), [])
            which.assert_not_called()
            runtimes.assert_not_called()
            missing = precheck.setup_problems(Path("/nonexistent-root"), cfg)
        self.assertEqual([problem["missing"] for problem in missing],
                         ["The program lintfake is not on PATH.", "The program buildfake is not on PATH.",
                          "Java 21 is not installed.", "Java 17 is not installed."])


if __name__ == "__main__":
    unittest.main()
