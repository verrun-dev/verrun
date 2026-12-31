"""verrun init --review-checks: the accepted checks against what init proposes today.

Small projects are built in a temporary folder and read by the real proposal code. No command of
the project is run and no model is called. What is proved: what is shown, what is written only with a yes and how,
what is refused, and that every other line of the file stays byte for byte.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

import sys

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import check, initialize, intake, review_checks
from verrun import main as app
from verrun.cli import cli
from verrun.core import ENGINE
from verrun.technologies import yarn

POM = "<project><modelVersion>4.0.0</modelVersion>{modules}</project>\n"
SHARED = ".verrun/verrun.toml"
YES = lambda prompt: "y"


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "shop"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")

    def put(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def maven(self, tested=("m1",), modules=("m1", "m2", "m3")):
        self.put("pom.xml", POM.format(modules="<modules>" + "".join(f"<module>{m}</module>" for m in modules)
                                       + "</modules>"))
        for module in modules:
            self.put(f"{module}/pom.xml", POM.format(modules=""))
            self.put(f"{module}/src/main/java/A.java", "class A {}\n")
            if module in tested:
                self.put(f"{module}/src/test/java/T.java", "class T {}\n")
        self.put("README.md", "# shop\n")
        self.commit()

    def python(self):
        self.put("src/calc.py", "def add(a, b):\n    return a + b\n")
        self.put("tests/test_calc.py", "import unittest\n\n\nclass T(unittest.TestCase):\n    pass\n")
        self.put("README.md", "# calc\n")
        self.commit()

    def commit(self):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "files")

    def today(self):
        found = review_checks.today_of(self.root)
        self.assertIsInstance(found, dict, found)
        return found["text"]

    def accept(self, text=None, change=None):
        """The shared file as an owner has it: today's proposal, or the proposal after a change to its text."""
        text = text if text is not None else self.today()
        if change:
            old, new = change
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.put(SHARED, text)
        return text

    def review(self, ask=None, as_json=False):
        lines = []
        code = review_checks.run(self.root, ENGINE, ask=ask, as_json=as_json, out=lines.append)
        return code, "\n".join(lines)

    def shared(self):
        return (self.root / SHARED).read_bytes()


class ReportsTest(Repository):
    THREE = ('reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml" }',
             'reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml", "m2" = "m2/target/surefire-reports/TEST-*.xml", '
             '"m3" = "m3/target/surefire-reports/TEST-*.xml" }')

    def setUp(self):
        super().setUp()
        self.maven()

    def test_three_groups_accepted_and_one_module_with_tests_is_one_difference_and_yes_fixes_it(self):
        text = self.today()
        self.assertIn(self.THREE[0], text)
        old = text.replace(*self.THREE).replace("[[quality.checks]]", "# the checks of the shop, kept by hand\n"
                                                                     "[[quality.checks]]")
        self.accept(old)
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("differs from today's proposal"), 1, output)
        self.assertIn("  - reports = { \"m1\"", output)
        self.assertIn("  + reports = { \"m1\" = \"m1/target/surefire-reports/TEST-*.xml\" }", output)
        self.assertIn("m2 has no test", output)
        self.assertIn("m3 has no test", output)
        self.assertNotIn(" old", output.lower())
        self.assertNotIn("wrong", output.lower())
        written = self.shared().decode()
        self.assertEqual(written, old.replace(self.THREE[1], self.THREE[0]), "only that value changed")
        self.assertIn("# the checks of the shop, kept by hand\n[[quality.checks]]", written)
        self.assertIn("Written: 1 line of .verrun/verrun.toml", output)

    def test_generated_report_rows_can_grow_and_shrink_without_changing_other_settings(self):
        original = self.accept()
        extra = [f"{name}/src/test/java/T.java" for name in ("m2", "m3")]
        for file in extra:
            self.put(file, "class T {}\n")
        expanded = self.today()
        self.assertEqual(expanded.count('reports."'), 3)
        code, output = self.review(ask=YES)
        self.assertEqual((code, self.shared().decode()), (0, expanded), output)
        for file in extra:
            (self.root / file).unlink()
        code, output = self.review(ask=YES)
        self.assertEqual((code, self.shared().decode()), (0, original), output)

    def test_user_comments_between_report_rows_are_never_overwritten(self):
        for name in ("m2", "m3"):
            self.put(f"{name}/src/test/java/T.java", "class T {}\n")
        original = self.accept(change=('reports."m2"', '# keep this\nreports."m2"'))
        (self.root / "m2/src/test/java/T.java").unlink()
        _, output = self.review(ask=YES)
        self.assertEqual(self.shared().decode(), original, output)

    def test_no_leaves_the_file_byte_for_byte(self):
        self.accept(change=self.THREE)
        before = self.shared()
        code, output = self.review(ask=lambda prompt: "n")
        self.assertEqual((code, self.shared()), (0, before))
        self.assertIn("differs from today's proposal", output)
        self.assertIn("Nothing was written.", output)

    def test_the_question_is_asked_once_and_without_a_terminal_nothing_is_written(self):
        self.accept(change=self.THREE)
        before, asked = self.shared(), []
        code, output = self.review(ask=lambda prompt: asked.append(prompt) or "no")
        self.assertEqual(asked, ["? Change these lines in .verrun/verrun.toml? [y/N]: "])
        code, output = self.review(ask=None)
        self.assertEqual((code, self.shared()), (0, before))
        self.assertIn("Nothing was written: nobody can answer here", output)

    def test_a_module_that_got_its_first_test_is_proposed_as_an_added_group(self):
        self.accept()
        self.put("m2/src/test/java/T.java", "class T {}\n")
        self.commit()
        code, output = self.review(ask=None)
        self.assertEqual(code, 0)
        self.assertIn("m2 has a test now, so a report group for it is proposed", output)
        self.assertIn('+ reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml", '
                      '"m2" = "m2/target/surefire-reports/TEST-*.xml" }', output)

    def test_maven_options_outside_copy_warn_at_init_and_review_without_reading_or_adding_them(self):
        self.put(".mvn/maven.config", "--offline\n-Dprivate=never_print_this\n")
        lines = []
        initialize.offer_checks(self.root, None, lines.append)
        output = "\n".join(lines)
        self.assertIn(".mvn/maven.config is outside the build copy", output)
        self.assertNotIn("never_print_this", output)
        self.assertNotIn(".mvn/", self.accept())
        self.assertIn(".mvn/maven.config is outside the build copy", self.review()[1])
        data = json.loads(self.review(as_json=True)[1])
        self.assertEqual(data["differences"], [])
        self.assertIn(".mvn/maven.config", data["warnings"][0])
        self.assertNotIn("never_print_this", str(data))

    def test_maven_options_explicitly_included_are_kept_during_other_review_changes(self):
        self.put(".mvn/maven.config", "--offline\n")
        self.accept(self.today().replace("[workspace]\nfiles = [", '[workspace]\nfiles = [".mvn/maven.config", ')
                    .replace(*self.THREE))
        data = json.loads(self.review(as_json=True)[1])
        self.assertNotIn("warnings", data)
        item = next(d for d in data["differences"] if d["table"] == "workspace")
        self.assertFalse(item["writable"])
        self.assertIn("Maven options", item["why"])
        self.assertEqual(self.review(ask=YES)[0], 0)
        self.assertIn(b".mvn/maven.config", self.shared())
        self.assertIn(self.THREE[0].encode(), self.shared())

    def test_equal_settings_report_the_outcome_between_header_and_footer(self):
        self.accept()
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0)
        self.assertIn("Verrun init --review-checks", output)
        self.assertIn("The accepted checks are what init proposes today.", output)
        self.assertTrue(output.endswith("✓ Review complete"))

    def test_a_check_the_owner_added_by_hand_is_yours_kept_and_never_removed(self):
        text = self.accept(change=self.THREE)
        self.put(SHARED, text + '\n[[quality.checks]]\nname = "MINE"\nargv = ["make", "lint"]\nreports = { x = "target/r.xml" }\n')
        before = self.shared().decode()
        code, output = self.review(ask=YES)
        self.assertIn("quality.checks[MINE] · yours, kept", output)
        self.assertIn("MINE", self.shared().decode())
        self.assertIn('name = "MINE"', self.shared().decode(), "the owner's check is still there")

    def test_the_json_document_lists_the_differences_and_writes_nothing(self):
        self.accept(change=self.THREE)
        before, asked = self.shared(), []
        code, output = self.review(ask=lambda prompt: asked.append(prompt) or "y", as_json=True)
        document = json.loads(output)
        self.assertEqual((code, asked, self.shared()), (0, [], before))
        item, = document["differences"]
        self.assertEqual((item["table"], item["key"], item["writable"]), ("quality.checks[MAVEN]", "reports", True))
        self.assertEqual(sorted(item["accepted"]), ["m1", "m2", "m3"])
        self.assertEqual(list(item["today"]), ["m1"])


class QualityReviewTest(Repository):
    def test_new_module_enters_reports_workspace_and_test_scope_together(self):
        self.maven()
        self.accept()
        self.maven(tested=("m1", "warehouse"), modules=("m1", "m2", "m3", "warehouse"))
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        cfg = initialize.load_project(self.root, ENGINE)
        self.assertIn("warehouse", cfg["quality"]["modules"])
        self.assertIn("warehouse", cfg["quality"]["checks"][0]["reports"])
        intake.validate_scope(self.root, cfg, {"paths": [], "verification": "red", "red_suite": "WarehouseTest",
                                              "test_files": ["warehouse/src/test/java/WarehouseTest.java"],
                                              "implementation_files": ["warehouse/src/main/java/A.java"]})

    def test_first_kotlin_module_adds_gradle_build_directory_and_module(self):
        for path in ("gradlew", "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar",
                     "app/build.gradle.kts", "app/src/test/java/AppTest.java"):
            self.put(path)
        (self.root / "gradlew").chmod(0o755)
        self.put("settings.gradle.kts", 'include("app")\n')
        self.commit()
        self.accept()
        self.put("settings.gradle.kts", 'include("app", "warehouse")\n')
        self.put("warehouse/build.gradle.kts")
        self.put("warehouse/src/test/kotlin/StockTest.kt")
        self.commit()
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        quality = initialize.load_project(self.root, ENGINE)["quality"]
        self.assertEqual(quality["modules"], ["app", "warehouse"])
        self.assertEqual([r["path"] for r in quality["module_layout"]], ["app", "warehouse"])
        self.assertIn(".kotlin", quality["build_directories"])
        self.assertIn("warehouse", quality["checks"][0]["reports"])

    def starter(self):
        _, files = yarn.starter(self.root.name, "")
        for name, content in files.items():
            self.put(name, content)
        self.commit()

    def test_committed_lock_updates_install_by_name_and_preserves_the_owners_step(self):
        self.starter()
        extra = '[[quality.prepare]]\nname = "MINE"\nargv = ["make", "setup"]\n\n'
        original = self.accept(change=("[[quality.prepare]]", extra + "[[quality.prepare]]"))
        self.put("yarn.lock", "# yarn lockfile v1\n")
        self.commit()
        code, output = self.review(as_json=True)
        self.assertEqual((code, self.shared().decode()), (0, original))
        self.assertEqual([(d["table"], d["key"], d["writable"]) for d in json.loads(output)["differences"]],
                         [("quality.prepare[YARN-INSTALL]", "argv", True),
                          ("quality.prepare[YARN-INSTALL]", "inputs", True)])
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        first, install = initialize.load_project(self.root, ENGINE)["quality"]["prepare"]
        self.assertEqual(first, {"name": "MINE", "argv": ["make", "setup"]})
        self.assertEqual(install["argv"], ["yarn", "install", "--frozen-lockfile"])
        self.assertEqual(install["inputs"], ["package.json", "yarn.lock"])
        self.assertIn(extra, self.shared().decode())

    def test_quality_settings_are_compared_once_without_nested_tables_or_owner_policy(self):
        self.starter()
        today = self.today().replace("[quality]\n", "[quality]\nrequire_all_java_versions = false\n")
        self.accept(today.replace('build_directories = [', 'build_directories = ["scratch", ')
                    .replace('build_paths = [', 'build_paths = ["temp/build/", ')
                    .replace('runtime_programs = [', 'runtime_programs = ["other", ')
                    .replace('COREPACK_HOME = "corepack"', 'COREPACK_HOME = "other"'))
        code, output = self.review(ask=YES)
        self.assertEqual((code, self.shared().decode()), (0, today), output)
        self.assertEqual(output.count("differs from today's proposal"), 4, output)

    def test_an_unmatched_prepare_step_is_kept_and_new_step_is_manual(self):
        self.starter()
        original = self.accept(change=('name = "YARN-INSTALL"', 'name = "MINE"'))
        code, output = self.review(ask=YES)
        self.assertEqual((code, self.shared().decode()), (0, original))
        self.assertIn("quality.prepare[MINE] · yours, kept", output)
        self.assertIn('[[quality.prepare]] name = "YARN-INSTALL"', output)


class WritingTest(Repository):
    def setUp(self):
        super().setUp()
        self.maven()

    def test_a_value_that_spans_several_lines_is_changed_by_hand_and_not_written(self):
        text = self.today()
        start = text.index("source_extensions = ")
        end = text.index("\n", start)
        self.accept(text[:start] + 'source_extensions = [\n  ".java",\n  ".kt",\n]' + text[end:])
        before = self.shared()
        asked = []
        code, output = self.review(ask=lambda prompt: asked.append(prompt) or "y")
        self.assertEqual((code, asked, self.shared()), (0, [], before), "nothing can be written, so nothing is asked")
        self.assertIn("Change by hand:", output)
        self.assertIn('source_extensions = [".java"]', output)

    def test_a_file_changed_between_comparing_and_writing_is_refused(self):
        self.accept(change=('reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml" }',
                            'reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml", "m2" = "m2/target/surefire-reports/TEST-*.xml" }'))

        def answer(prompt):
            (self.root / SHARED).write_text((self.root / SHARED).read_text() + "# edited meanwhile\n")
            return "y"
        code, output = self.review(ask=answer)
        self.assertEqual(code, 1)
        self.assertIn("changed after it was compared", output)
        self.assertTrue(self.shared().decode().endswith("# edited meanwhile\n"), "the owner's edit is untouched")
        self.assertIn('"m2" = "m2/target/surefire-reports/TEST-*.xml"', self.shared().decode())

    def test_a_link_is_refused(self):
        self.accept()
        real = self.root / "elsewhere.toml"
        (self.root / SHARED).rename(real)
        (self.root / SHARED).symlink_to(real)
        code, output = self.review(ask=YES)
        self.assertEqual(code, 1)
        self.assertIn("is a link", output)

    def test_a_result_that_does_not_load_is_put_back(self):
        self.accept(change=('reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml" }',
                            'reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml", "m2" = "m2/target/surefire-reports/TEST-*.xml" }'))
        before = self.shared()
        original = initialize.load_project
        calls = []

        def refusing(root, engine=ENGINE):
            calls.append(1)
            if len(calls) > 1:
                raise ValueError("refused for the test")
            return original(root, engine)
        initialize.load_project = refusing
        self.addCleanup(setattr, initialize, "load_project", original)
        code, output = self.review(ask=YES)
        self.assertEqual((code, self.shared()), (1, before))
        self.assertIn("The old content is back.", output)

    def test_the_trailing_comment_of_a_changed_line_is_kept(self):
        self.accept(change=('reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml" }',
                            'reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml", "m2" = "m2/target/surefire-reports/TEST-*.xml" }  # mine'))
        self.review(ask=YES)
        self.assertIn('TEST-*.xml" }  # mine', self.shared().decode())


class OpenTasksTest(Repository):
    def setUp(self):
        super().setUp()
        self.maven()
        self.accept(change=('reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml" }',
                            'reports = { "m1" = "m1/target/surefire-reports/TEST-*.xml", "m2" = "m2/target/surefire-reports/TEST-*.xml" }'))

    def task(self, name, stage):
        self.put(f".verrun/local/tasks/{name}/intake.json", "{}")
        self.put(f".verrun/local/{name}/state.json", json.dumps({"stage": stage}))

    def test_open_tasks_are_named_after_a_change_and_nothing_is_approved(self):
        self.task("F001", "REFINED")
        self.task("F002", "COMPLETED")
        self.task("F003", "CANCELLED")
        code, output = self.review(ask=YES)
        self.assertIn("Open tasks need verrun approve ID --baseline once: F001", output)
        self.assertNotIn("F002", output.split("Open tasks")[1])
        self.assertFalse((self.root / ".verrun/local/F001/approvals").exists())

    def test_no_line_when_no_task_is_open_or_nothing_was_changed(self):
        code, output = self.review(ask=YES)
        self.assertNotIn("Open tasks", output)
        self.task("F001", "REFINED")
        code, output = self.review(ask=lambda prompt: "n")
        self.assertNotIn("Open tasks", output)


class NoSettingsTest(Repository):
    def test_without_verrun_toml_init_comes_first_and_the_exit_is_1(self):
        self.maven()
        code, output = self.review()
        self.assertEqual(code, 1)
        self.assertIn("init first", output)

    def test_a_repository_that_gets_no_proposal_says_why_and_exits_0(self):
        self.put("notes.txt", "nothing to build\n")
        self.commit()
        self.put(SHARED, 'schema_version = 2\nproject = "x"\n')
        code, output = self.review()
        self.assertEqual(code, 0)
        self.assertIn("No build and test checks are proposed for this repository:", output)


class PythonProjectTest(Repository):
    def test_a_python_project_with_today_s_lines_is_equal_and_a_changed_check_is_shown(self):
        self.python()
        self.accept()
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0)
        self.assertIn("The accepted checks are what init proposes today.", output)
        self.accept(change=('"--discover", "tests"]', '"--discover", "tests", "--jobs", "1"]'))
        code, output = self.review(ask=None)
        self.assertIn("quality.checks[UNITTEST] · argv differs from today's proposal", output)


class ClassificationTest(Repository):
    def test_changelog_is_a_documentation_file_only_when_the_file_exists(self):
        self.maven()
        self.assertNotIn("CHANGELOG.md", self.today())
        self.put("CHANGELOG.md", "# Changelog\n")
        self.commit()
        text = self.today()
        self.assertIn('documentation_files = ["README.md", "CHANGELOG.md"]', text)

    def test_review_shows_that_line_for_a_project_that_has_the_file(self):
        self.maven()
        accepted = self.today()
        self.accept(accepted)
        self.put("CHANGELOG.md", "# Changelog\n")
        self.commit()
        code, output = self.review(ask=None)
        self.assertIn('+ documentation_files = ["README.md", "CHANGELOG.md"]', output)
        self.assertIn("CHANGELOG.md exists in this repository, so a task may change it", output)


class CheckLastLineTest(unittest.TestCase):
    def found(self, problem):
        group = {"label": "shop", "pattern": "p", "files": [], "tests": 0, "failures": 0, "errors": 0, "skipped": 0,
                 "suites": [], "problem": problem}
        item = {"name": "MAVEN", "ran": True, "passed": False, "exit_code": 0, "seconds": 1.0, "jdk": None,
                "could_not_fetch": False, "printed_expected_output": None, "groups": [group], "failures": [],
                "command": ["mvn", "verify"]}
        return {"root": "/r", "source_files": 1, "source_problem": None, "checks": [item], "changed_source_files": [],
                "written_outside_build_directories": [], "stopped": None, "red": "x", "logs": "l", "seconds": 1.0,
                "passed": False, "readiness": None}

    def test_an_empty_group_ends_the_text_with_the_pointer(self):
        for problem in ("no report matched shop/target/*.xml", "the reports ran no test"):
            with self.subTest(problem=problem):
                last = check.text(self.found(problem)).splitlines()
                self.assertEqual(last[-4:-2], ["The checks may differ from today's proposal.", f"    {cli()} init --review-checks"])
                self.assertTrue(last[-2].startswith("✗ Check failed"))
                self.assertTrue(last[-1].startswith("─"))

    def test_another_reason_does_not(self):
        text = check.text(self.found("2 skipped: a skipped test has not passed"))
        self.assertNotIn("review-checks", text)
        self.assertTrue(text.splitlines()[-2].startswith("✗ Check failed"))


class AcceptedTestLayoutTest(Repository):
    def test_a_source_like_module_already_classified_as_a_test_is_protected(self):
        self.python()
        self.put("src/special/test_calc.py", "def score(items):\n    return len(items)\n")
        self.commit()
        text = self.accept()
        self.assertEqual(json.loads(self.review(as_json=True)[1])["proposal"], "a Python project tested with unittest")
        for extra in ('test_directories = ["tests", "src/special"]',
                      'test_directories = ["tests"]\ntest_patterns = ["test_*.py"]'):
            with self.subTest(extra=extra):
                saved = self.accept(text, ('test_directories = ["tests"]', extra))
                code, result = self.review(as_json=True)
                self.assertEqual(code, 0, result)
                doc = json.loads(result)
                self.assertIsNone(doc["proposal"])
                self.assertIn("reclassify", doc["reason"])
                self.assertEqual(doc["differences"], [])
                self.assertEqual(self.shared(), saved.encode())


class MultipleProposalsReviewTest(Repository):
    def dual_python(self):
        self.put("pyproject.toml", '[project]\nname = "dual"\n\n[tool.pytest.ini_options]\npythonpath = ["src"]\n')
        self.put("src/calc.py", "def add(a, b):\n    return a + b\n")
        self.put("tests/test_calc.py", "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n")
        self.put("README.md", "# dual\n")
        self.put("AGENTS.md", "# agents\n")
        self.commit()

    def test_unambiguous_accepted_choice_among_multiple_proposals_is_selected_automatically(self):
        self.dual_python()
        answers = iter(["2", "y"])
        self.assertEqual(initialize.init(self.root, ENGINE, ask=lambda _: next(answers), out=lambda _: None), 0)
        code, output = self.review(ask=None)
        self.assertEqual(code, 0, output)
        self.assertIn("The accepted checks are what init proposes today.", output)

        self.put("CHANGELOG.md", "# Changelog\n")
        self.commit()
        code, json_out = self.review(as_json=True)
        self.assertEqual(code, 0, json_out)
        doc = json.loads(json_out)
        self.assertEqual(doc["proposal"], "a Python project tested with pytest")
        self.assertTrue(any(d["key"] == "documentation_files" for d in doc["differences"]))

    def test_ambiguous_proposals_prompt_in_terminal_explain_in_json_and_leave_files_unchanged_on_no_or_enter(self):
        self.dual_python()
        answers = iter(["2", "y"])
        self.assertEqual(initialize.init(self.root, ENGINE, ask=lambda _: next(answers), out=lambda _: None), 0)
        pytest_text = (self.root / SHARED).read_text()
        self.put("CHANGELOG.md", "# Changelog\n")
        self.commit()

        # Shape 1: custom check name (zero matching proposal entry sets).
        custom = pytest_text.replace('name = "PYTEST"', 'name = "CUSTOM"')
        # Shape 2: both UNITTEST and PYTEST present (two matching proposal entry sets).
        both = pytest_text + (
            '\n[[quality.checks]]\nname = "UNITTEST"\n'
            'argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/tests.xml", "--discover", "tests"]\n'
            'reports = { tests = "build/tests.xml" }\n'
        )
        for label, accepted_text in (("custom", custom), ("both", both)):
            with self.subTest(shape=label):
                self.put(SHARED, accepted_text)
                before = self.shared()

                # Non-interactive text explains the choices without writing.
                code, non_tty = self.review(ask=None)
                self.assertEqual((code, self.shared()), (0, before))
                self.assertIn("Multiple build and test configurations match .verrun/verrun.toml", non_tty)
                self.assertNotIn("No build and test checks are proposed", non_tty)

                # --json explains the matching choices and commands without writing.
                code, json_out = self.review(ask=YES, as_json=True)
                self.assertEqual((code, self.shared()), (0, before))
                doc = json.loads(json_out)
                self.assertIsNone(doc["proposal"])
                self.assertEqual(doc["differences"], [])
                self.assertIn("multiple build configurations match", doc["reason"])
                self.assertEqual([item["shape"] for item in doc["choices"]],
                                 ["a Python project tested with unittest", "a Python project tested with pytest"])
                self.assertTrue(all(item["commands"] for item in doc["choices"]))

                # Enter or "n" at the proposal choice prompt leaves .verrun/verrun.toml untouched.
                for skip in ("", "n"):
                    code, skipped = self.review(ask=lambda _: skip)
                    self.assertEqual((code, self.shared()), (0, before))
                    self.assertIn("No proposal selected. Nothing was written.", skipped)

                # Choosing a proposal then answering "n" or Enter at the write prompt also leaves the file untouched.
                for decline in ("n", ""):
                    picked = iter(["2", decline])
                    code, chosen = self.review(ask=lambda _: next(picked))
                    self.assertEqual((code, self.shared()), (0, before))
                    self.assertIn("Compared .verrun/verrun.toml with the proposal for a Python project tested with pytest.",
                                  " ".join(chosen.split()))
                    self.assertIn("Nothing was written.", chosen)

        # Choosing a proposal and confirming "y" applies the writable difference (CHANGELOG.md) while keeping CUSTOM.
        self.put(SHARED, custom)
        approved = iter(["2", "y"])
        code, written = self.review(ask=lambda _: next(approved))
        self.assertEqual(code, 0, written)
        updated = (self.root / SHARED).read_text()
        self.assertIn("CHANGELOG.md", updated)
        self.assertIn('name = "CUSTOM"', updated)


class LockfileDeletionAndMigrationTest(Repository):
    def js_repo(self, lock="yarn.lock", lock_text="# yarn lockfile v1\n", package=None):
        self.put("package.json", package or '{"name": "shop", "devDependencies": {"vitest": "2.1.9"}}\n')
        self.put(lock, lock_text)
        self.put("src/a.ts", "export const a = 1;\n")
        self.put("src/a.test.ts", 'import { it } from "vitest";\nit("works", () => {});\n')
        self.put("README.md", "# shop\n")
        self.put("AGENTS.md", "# agents\n")
        self.commit()

    def test_unstaged_deleted_lockfile_without_git_rm_is_excluded_from_discovery(self):
        self.js_repo()
        self.accept()
        (self.root / "yarn.lock").unlink()
        self.put("package-lock.json", '{"name": "shop", "lockfileVersion": 3}\n')
        found = initialize.tracked(self.root)
        self.assertNotIn("yarn.lock", found)
        self.assertIn("package-lock.json", found)
        today = review_checks.today_of(self.root)
        self.assertIsInstance(today, dict, today)
        self.assertEqual(today["shape"], "a TypeScript/JavaScript project using npm and Vitest")

    def test_yarn_classic_and_berry_migrate_to_npm_and_pnpm_preserving_custom_entries_and_comments(self):
        cases = (
            ("classic-to-npm", None, False, "package-lock.json", '{"name": "shop", "lockfileVersion": 3}\n', "NPM-INSTALL"),
            ("classic-to-pnpm", None, False, "pnpm-lock.yaml", 'lockfileVersion: "9.0"\n', "PNPM-INSTALL"),
            ("berry-to-npm", '{"name": "shop", "packageManager": "yarn@4.6.0", "devDependencies": {"vitest": "2.1.9"}}\n',
             True, "package-lock.json", '{"name": "shop", "lockfileVersion": 3}\n', "NPM-INSTALL"),
            ("berry-to-pnpm", '{"name": "shop", "packageManager": "yarn@4.6.0", "devDependencies": {"vitest": "2.1.9"}}\n',
             True, "pnpm-lock.yaml", 'lockfileVersion: "9.0"\n', "PNPM-INSTALL"),
        )
        for label, package, is_berry, new_lock, new_lock_text, target_name in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as folder:
                    repo = Path(folder).resolve() / label
                    repo.mkdir()
                    git(repo, "init", "-q", "-b", "main")
                    old_root = self.root
                    self.root = repo
                    try:
                        self.js_repo(package=package)
                        if is_berry:
                            self.put(".yarnrc.yml", "nodeLinker: pnp\n")
                            self.commit()
                        text = self.today()
                        text = text.replace(
                            "[[quality.prepare]]",
                            '# keep owner block comment\n[[quality.prepare]]\nname = "MINE"\nargv = ["node", "-v"]\n\n[[quality.prepare]]',
                            1,
                        )
                        text = text.replace(
                            'argv = ["yarn", "install",',
                            'argv = ["yarn", "install",',
                        )
                        for line in text.splitlines():
                            if line.startswith('argv = ["yarn", "install"'):
                                text = text.replace(line, line + "  # keep trailing note", 1)
                                break
                        text += '\n[[quality.checks]]\nname = "LINT"\nargv = ["node", "--check", "src/a.ts"]\n'
                        self.accept(text)
                        (self.root / "yarn.lock").unlink()  # no git rm
                        if is_berry:
                            (self.root / ".yarnrc.yml").unlink()
                            self.put("package.json", '{"name": "shop", "devDependencies": {"vitest": "2.1.9"}}\n')
                        self.put(new_lock, new_lock_text)
                        before = self.shared()

                        # --json, "n", and Enter show differences without modifying .verrun/verrun.toml.
                        code, json_out = self.review(ask=YES, as_json=True)
                        self.assertEqual((code, self.shared()), (0, before), json_out)
                        diffs = json.loads(json_out)["differences"]
                        keys = {(item["table"], item["key"]) for item in diffs}
                        self.assertIn(("quality.prepare[YARN-INSTALL]", "name"), keys)
                        self.assertIn(("quality.prepare[YARN-INSTALL]", "argv"), keys)
                        self.assertIn(("quality.prepare[YARN-INSTALL]", "inputs"), keys)
                        self.assertIn(("quality.prepare[YARN-INSTALL]", "outputs"), keys)
                        self.assertIn(("quality.prepare[YARN-INSTALL]", "failure_output"), keys)
                        self.assertIn(("quality", "build_paths"), keys)
                        self.assertIn(("quality", "cache_env"), keys)
                        self.assertIn(("quality", "runtime_programs"), keys)
                        self.assertIn(("workspace", "files"), keys)

                        for decline in ("n", ""):
                            code, declined = self.review(ask=lambda _: decline)
                            self.assertEqual((code, self.shared()), (0, before), declined)
                            self.assertIn("Nothing was written.", declined)

                        # Confirming "y" migrates YARN-INSTALL safely and keeps custom entries and comments.
                        code, applied = self.review(ask=YES)
                        self.assertEqual(code, 0, applied)
                        updated = self.shared().decode()
                        self.assertIn(f'name = "{target_name}"', updated)
                        self.assertIn("# keep owner block comment", updated)
                        self.assertIn("# keep trailing note", updated)
                        self.assertIn('name = "MINE"', updated)
                        self.assertIn('name = "LINT"', updated)
                        loaded = initialize.load_project(self.root, ENGINE)
                        self.assertEqual([step["name"] for step in loaded["quality"]["prepare"]], ["MINE", target_name])
                        self.assertEqual([item["name"] for item in loaded["quality"]["checks"]], ["VITEST", "LINT"])

                        # Follow-up review is clean while custom entries remain reported as yours, kept.
                        code, after = self.review(ask=None)
                        self.assertEqual(code, 0, after)
                        self.assertIn("The accepted checks are what init proposes today.", after)
                        self.assertIn("Yours, kept: MINE", after)
                        self.assertIn("Yours, kept: LINT", after)
                    finally:
                        self.root = old_root

    def test_pre_write_validation_never_touches_settings_file_when_custom_step_breaks(self):
        self.js_repo()
        text = self.today().replace(
            "[[quality.prepare]]",
            '[[quality.prepare]]\nname = "MINE"\nargv = ["node", "-v"]\noutputs = [".yarn/cache/custom"]\n\n[[quality.prepare]]',
            1,
        )
        self.accept(text)
        (self.root / "yarn.lock").unlink()
        self.put("package-lock.json", '{"name": "shop", "lockfileVersion": 3}\n')
        target = self.root / SHARED
        before_bytes = target.read_bytes()
        before_ino = target.stat().st_ino
        code, output = self.review(ask=YES)
        self.assertEqual(code, 1, output)
        self.assertIn("Not written: the changed file did not load", output)
        self.assertEqual(target.read_bytes(), before_bytes)
        self.assertEqual(target.stat().st_ino, before_ino, "invalid candidate must never replace the file on disk")


class CommandLineTest(Repository):
    def test_the_flag_reaches_the_command_and_json_alone_is_refused(self):
        self.maven()
        self.accept()
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = app.main(["init", "--review-checks", "--json"], self.root)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["differences"], [])
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with self.assertRaises(Exception):
                app.main(["init", "--json"], self.root)


class ModuleLayoutReviewTest(Repository):
    def test_strict_dependency_selector_can_be_reviewed_without_importing_a_new_graph(self):
        self.put("pom.xml", POM.format(modules="<modules><module>api</module><module>lib</module></modules>"))
        self.put("lib/pom.xml", "<project><groupId>s</groupId><artifactId>core</artifactId>"
                 "<build><plugins><plugin><artifactId>maven-surefire-plugin</artifactId>"
                 "<configuration><failIfNoTests>true</failIfNoTests></configuration></plugin></plugins></build>"
                 "</project>")
        self.put("api/pom.xml", "<project><groupId>s</groupId><artifactId>app</artifactId>"
                 "<dependencies><dependency><groupId>s</groupId><artifactId>core</artifactId>"
                 "</dependency></dependencies></project>")
        self.put("api/src/test/java/AppTest.java")
        self.put("lib/src/test/kotlin/demo/PriceTest.kt", "package demo\nclass PriceTest { @Test fun ok() {} }")
        self.commit()
        original = self.today().split("[[quality.module_layout]]")[0]
        original = original.replace('selector_kind = "jvm_class"\n', "").replace('"-Dkotlin.compiler.daemon=false", ', "")
        original = original.replace("-Dtest={class},demo.PriceTest", "-Dtest={class}")
        self.accept(original)
        code, data = self.review(ask=YES, as_json=True)
        self.assertEqual(code, 0, data)
        writable = [(i["table"], i["key"]) for i in json.loads(data)["differences"] if i["writable"]]
        self.assertEqual(writable, [("quality.red", "argv")])
        self.assertEqual(self.review(ask=lambda _: "n")[0], 0)
        self.assertEqual(self.shared().decode(), original)
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.shared().decode(), original.replace("-Dtest={class}", "-Dtest={class},demo.PriceTest"))
        custom = self.accept(self.today().replace("-Dtest={class},demo.PriceTest", "-Dtest={class}#specific"))
        self.assertIn("#specific", custom)
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.shared().decode(), custom)

    def prepare(self):
        self.put("pom.xml", POM.format(modules="<modules><module>api</module><module>lib/core</module></modules>"))
        self.put("lib/core/pom.xml", "<project><groupId>s</groupId><artifactId>core</artifactId></project>")
        self.put("api/pom.xml", "<project><groupId>s</groupId><artifactId>app</artifactId></project>")
        self.put("api/src/test/java/AppTest.java")
        self.commit()
        self.accept()
        self.put("api/pom.xml", "<project><groupId>s</groupId><artifactId>app</artifactId>"
                 "<dependencies><dependency><groupId>s</groupId><artifactId>core</artifactId>"
                 "</dependency></dependencies></project>")
        self.commit()

    def test_nested_graph_edits_require_consent_and_are_visible_in_json(self):
        self.prepare()
        original = self.shared()
        code, data = self.review(ask=YES, as_json=True)
        self.assertEqual(code, 0, data)
        self.assertIn("module_layout", json.loads(data)["differences"][0]["key"])
        self.assertEqual(self.shared(), original)
        self.assertEqual(self.review(ask=lambda _: "n")[0], 0)
        self.assertEqual(self.shared(), original)
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        self.assertIn("depends_on", output)
        self.assertEqual(self.shared().decode(), self.today())

    def test_adds_the_first_graph_after_consent(self):
        self.maven(modules=("m1", "m2"))
        self.accept()
        for module in ("m1", "m2"):
            self.put(f"{module}/pom.xml", f"<project><groupId>s</groupId><artifactId>{module}</artifactId></project>")
        self.commit()
        old = self.shared()
        self.assertNotIn(b"module_layout", old)
        self.assertEqual(self.review()[0], 0)
        self.assertEqual(self.shared(), old)
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        self.assertEqual(tomllib.loads(self.shared().decode()), tomllib.loads(self.today()))

    def test_owner_comment_requires_manual_graph_review_and_never_a_partial_update(self):
        self.prepare()
        self.put(SHARED, self.shared().decode().replace("depends_on = []", "depends_on = [] # owner"))
        self.put("lib/core/src/test/java/T.java")
        self.commit()
        before = self.shared()
        code, output = self.review(ask=YES)
        self.assertEqual(code, 0, output)
        self.assertIn("Change by hand", output)
        self.assertEqual(self.shared(), before)


if __name__ == "__main__":
    unittest.main()
