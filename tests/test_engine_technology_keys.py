"""General engine keys for tools beyond Maven, Gradle and Python: a synthetic Yarn and Vitest project end to end.

No real yarn, node or vitest runs: the fake process writes what those tools would write.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.intake import validate_scope
from verrun.workflow import Workflow
from verrun.classification import file_rules
from verrun.core import Blocked, build_output, load_config, sources_in_build_folders
from verrun.evidence.junit import JUnitParser
from verrun.providers import ProcessResult
from verrun.quality import Quality, module_of, red_command

MARK = "[technology keys]"
SETTINGS = textwrap.dedent('''\
    schema_version = 2
    project = "shop"

    [quality]
    diff = ["git", "diff", "--check"]
    build_directories = ["node_modules", "coverage"]
    build_paths = [".yarn/cache/", ".yarn/install-state.gz", "reports/"]
    runtime_programs = ["node", "yarn"]
    cache_env = { YARN_CACHE_FOLDER = "yarn", COREPACK_HOME = "corepack" }

    [[quality.prepare]]
    name = "YARN-INSTALL"
    argv = ["yarn", "install", "--immutable"]
    inputs = ["package.json", "yarn.lock"]
    outputs = ["node_modules/", ".yarn/cache/"]
    failure_output = ["ENOTFOUND", "EAI_AGAIN"]

    [quality.red]
    argv = ["yarn", "vitest", "run", "{test_file}", "--reporter=junit", "--outputFile=reports/red.xml"]
    reports = "reports/red.xml"
    selector_kind = "file_path"
    failure_text = "attribute_or_body"
    report_identity = "classname_path"

    [[quality.checks]]
    name = "VITEST"
    argv = ["yarn", "vitest", "run", "--reporter=junit", "--outputFile=reports/junit.xml"]
    reports = { tests = "reports/junit.xml" }

    [workspace]
    files = ["package.json", "yarn.lock", "README.md"]
    prefixes = ["src/", ".yarn/releases/"]

    [classification]
    source_extensions = [".ts"]
    production_directories = ["src"]
    test_directories = []
    test_patterns = ["*.test.ts", "*.spec.ts"]
    documentation_extensions = [".md"]
    documentation_files = ["README.md"]
    documentation_directories = []
    ''')

RED_XML = '''<?xml version="1.0"?>
<testsuites tests="2" failures="1" errors="0" skipped="0">
  <testsuite name="src/cart.test.ts" tests="2" failures="1" errors="0" skipped="0">
    <testcase classname="src/cart.test.ts" name="keeps the total"/>
    <testcase classname="src/cart.test.ts" name="adds the fee">
      <failure type="AssertionError">AssertionError: expected 79 to be 0 // F001 the fee is added</failure>
    </testcase>
  </testsuite>
</testsuites>
'''


def load(text):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "verrun.toml"
        path.write_text(text)
        return load_config(path, include_local=False)


class ConfigurationTest(unittest.TestCase):
    def test_the_yarn_settings_load(self):
        cfg = load(SETTINGS)
        quality = cfg["quality"]
        self.assertIn(".yarn/cache/", quality["build_directories"], f"{MARK} build_paths count as build output")
        self.assertTrue(build_output(".yarn/cache/left-pad.zip", quality["build_directories"]), MARK)
        self.assertTrue(build_output(".yarn/install-state.gz", quality["build_directories"]), MARK)
        self.assertFalse(build_output(".yarn/releases/yarn-4.cjs", quality["build_directories"]),
                         f"{MARK} the tracked Yarn release is a source file")
        self.assertTrue(build_output("packages/a/node_modules/x/index.js", quality["build_directories"]),
                        f"{MARK} a plain folder name still counts at any depth")
        self.assertEqual(sources_in_build_folders([".yarn/cache/x.zip"], quality["build_directories"]),
                         [(".yarn/cache/x.zip", ".yarn/cache/")], f"{MARK} the anchored entry is named")
        self.assertEqual(module_of("reports/junit.xml", quality["build_directories"]), "",
                         f"{MARK} a report under a root build path has no module")

    def test_build_directories_and_build_paths_stay_distinct(self):
        with self.assertRaisesRegex(Blocked, "build_directories lists folder names"):
            load(SETTINGS.replace('build_directories = ["node_modules", "coverage"]',
                                  'build_directories = ["node_modules", ".yarn/cache/"]'))
        with self.assertRaisesRegex(Blocked, "build_paths lists folders ending in / or files"):
            load(SETTINGS.replace('build_paths = [".yarn/cache/", ".yarn/install-state.gz", "reports/"]',
                                  'build_paths = ["node_modules"]'))

    def test_colocated_tests_are_tests(self):
        rules = load(SETTINGS)["file_rules"]
        self.assertEqual(rules.category("src/cart.test.ts"), "test", f"{MARK} a colocated test")
        self.assertEqual(rules.category("src/deep/cart.spec.ts"), "test", f"{MARK} at any depth")
        self.assertEqual(rules.category("src/cart.ts"), "production", f"{MARK} the code beside it")
        self.assertTrue(rules.writable_test("src/cart.test.ts"), MARK)
        self.assertFalse(rules.writable_production("src/cart.test.ts"), f"{MARK} a test is never production")

    def test_invalid_settings_are_refused(self):
        cases = {
            'build_paths = [".yarn/cache/", ".yarn/install-state.gz", "reports/"]': 'build_paths = ["/abs/"]',
            'cache_env = { YARN_CACHE_FOLDER = "yarn", COREPACK_HOME = "corepack" }': 'cache_env = { PATH = "x" }',
            'outputs = ["node_modules/", ".yarn/cache/"]': 'outputs = ["src/"]',
            'test_patterns = ["*.test.ts", "*.spec.ts"]': 'test_patterns = ["src/*.test.ts"]',
            'report_identity = "classname_path"': 'report_identity = "guess"',
            'failure_text = "attribute_or_body"': 'failure_text = "everything"',
            'runtime_programs = ["node", "yarn"]': 'runtime_programs = ["node; rm"]',
            'name = "YARN-INSTALL"': 'name = "VITEST"',
        }
        for old, new in cases.items():
            with self.subTest(new=new), self.assertRaises((Blocked, ValueError), msg=f"{MARK} {new}"):
                load(SETTINGS.replace(old, new))

    def test_test_directories_stay_required_without_patterns(self):
        with self.assertRaisesRegex(ValueError, "test_directories must name"):
            file_rules({"source_extensions": [".ts"], "production_directories": ["src"], "test_directories": [],
                        "documentation_extensions": [".md"], "documentation_files": [],
                        "documentation_directories": []})


class ParserTest(unittest.TestCase):
    def test_default_reading_is_unchanged(self):
        report = JUnitParser().parse(RED_XML.encode())
        failed = [case for suite in report.suites for case in suite.cases if case.status == "failure"]
        self.assertEqual(failed[0].message, "", f"{MARK} the attribute alone by default")
        self.assertIsNone(failed[0].identity.origin, f"{MARK} no origin by default")

    def test_body_and_classname_path(self):
        report = JUnitParser("attribute_or_body", "classname_path").parse(RED_XML.encode())
        failed = [case for suite in report.suites for case in suite.cases if case.status == "failure"]
        self.assertIn("F001 the fee is added", failed[0].message, f"{MARK} the body is read")
        self.assertEqual(failed[0].identity.origin, "src/cart.test.ts::adds the fee", f"{MARK} file::name")


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.work = self.root / "work"
        (self.work / "src").mkdir(parents=True)
        (self.work / "package.json").write_text("{}")
        (self.work / "yarn.lock").write_text("locked")
        (self.work / "src/cart.ts").write_text("export const fee = 0\n")
        (self.work / "src/cart.test.ts").write_text("test('adds the fee')\n")
        (self.work / ".yarn/releases").mkdir(parents=True)
        (self.work / ".yarn/releases/yarn-4.cjs").write_text("// yarn\n")
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        self.cfg = load(SETTINGS)
        self.task = {"red_suite": "src/cart.test.ts", "test_files": ["src/cart.test.ts"], "red_marker": "F001",
                     "red_selector_kind": "file_path"}
        self.calls = []

    def fake(self, install_code=0, install_output=""):
        def run(argv, cwd, **kwargs):
            self.calls.append((argv[:2], kwargs["env"]))
            if argv[:2] == ["yarn", "install"]:
                (cwd / "node_modules/vitest").mkdir(parents=True, exist_ok=True)
                (cwd / ".yarn/cache").mkdir(parents=True, exist_ok=True)
                (cwd / ".yarn/cache/vitest.zip").write_text("zip")
                return ProcessResult(argv, install_code, 0.1, install_output, "")
            (cwd / "reports").mkdir(exist_ok=True)
            (cwd / "reports/red.xml").write_text(RED_XML)
            return ProcessResult(argv, 1, 0.1, "", "")
        return run

    def test_file_selector_allows_multiple_test_folders_but_runs_only_the_selected_file(self):
        self.cfg = load(SETTINGS.replace('prefixes = ["src/",', 'prefixes = ["src/", "tests/",')
                        .replace('test_directories = []', 'test_directories = ["tests"]'))
        detail = dict(self.task, paths=[], implementation_files=["src/cart.ts"], verification="red",
                      test_files=["tests/cart.test.ts", "src/cart.test.ts"])
        validate_scope(self.work, self.cfg, detail)
        argv, _ = red_command(detail, self.cfg["quality"]["red"])
        self.assertEqual(argv[3], "src/cart.test.ts")
        self.assertNotIn("tests/cart.test.ts", argv)
        wording = Workflow.scope_wording(self)["test_scope"]
        self.assertIn("tests", wording)
        self.assertIn("*.test.ts", wording)
        self.assertNotIn("one top folder", wording)
        with self.assertRaises(Blocked):
            validate_scope(self.work, self.cfg, dict(detail, red_suite="tests/unapproved.test.ts"))
        self.cfg["quality"]["modules"] = ["tests", "src"]
        with self.assertRaisesRegex(Blocked, "one configured module"):
            validate_scope(self.work, self.cfg, detail)

    def test_pattern_only_project_can_explain_its_test_scope_during_refinement(self):
        wording = Workflow.scope_wording(self)["test_scope"]
        self.assertIn("*.test.ts", wording)
        self.assertNotIn("one top folder", wording)

    def test_red_prepares_once_reads_the_body_and_owns_the_colocated_test(self):
        quality = Quality(self.cfg, cache=self.root / "cache")
        with patch("verrun.quality.run_process", side_effect=self.fake()), redirect_stdout(StringIO()):
            records = quality.red(self.task, self.work, self.evidence)
            quality.red(self.task, self.work, self.evidence)
        self.assertEqual([call[0] for call in self.calls].count(["yarn", "install"]), 1,
                         f"{MARK} prepare runs once per working copy")
        self.assertTrue(records[-1]["passed"], f"{MARK} the RED is accepted: {records}")
        self.assertEqual(records[-1]["red_tests"][0]["suite"], "src/cart.test.ts", f"{MARK} the file owns the test")
        self.assertEqual(records[-1]["red_tests"][0]["name"], "adds the fee", MARK)
        env = self.calls[0][1]
        self.assertEqual(Path(env["YARN_CACHE_FOLDER"]), self.root / "cache/yarn", f"{MARK} one cache per variable")
        self.assertEqual(Path(env["COREPACK_HOME"]), self.root / "cache/corepack", MARK)

    def test_a_failed_prepare_is_a_blocked_environment(self):
        for code, output in ((1, ""), (0, "getaddrinfo ENOTFOUND registry.yarnpkg.com")):
            with self.subTest(code=code, output=output):
                self.calls.clear()
                quality = Quality(self.cfg)
                with patch("verrun.quality.run_process", side_effect=self.fake(code, output)), \
                        redirect_stdout(StringIO()):
                    records = quality.red(self.task, self.work, self.evidence)
                self.assertEqual(len(self.calls), 1, f"{MARK} the RED command never started")
                self.assertTrue(records[0]["environment_failure"], f"{MARK} never a writer's failure")
                self.assertFalse(records[0]["passed"], MARK)

    def test_a_prepare_step_that_writes_a_source_file_stops(self):
        def run(argv, cwd, **kwargs):
            (cwd / "src/cart.ts").write_text("changed\n")
            return ProcessResult(argv, 0, 0.1, "", "")

        with patch("verrun.quality.run_process", side_effect=run), redirect_stdout(StringIO()), \
                self.assertRaisesRegex(Blocked, "Prepare step YARN-INSTALL wrote outside its outputs"):
            Quality(self.cfg).red(self.task, self.work, self.evidence)

    def test_runtime_programs_join_the_runtime_identity(self):
        with patch("verrun.quality.java_runtimes", return_value={}), \
                patch("verrun.quality.shutil.which", side_effect=lambda name: None):
            identity = Quality(self.cfg).runtime_identity(self.work)
        self.assertIn("node", identity[0], f"{MARK} node is part of what saved evidence is bound to")
        self.assertIn("yarn", identity[0], MARK)


if __name__ == "__main__":
    unittest.main()
