"""The checks RED and GREEN run are the project's, written in [quality] of verrun.toml.

The controller holds them to a form it can run and to evidence it can read: a program with its arguments,
never a shell line, and JUnit XML with at least one run test in every group of reports. What is proved here
is that form, the reader, and that a project without Maven and Java runs through the same code as a Maven project.
No program starts: the process runner is replaced.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_verrun as legacy
import test_fast_flow as fast
from verrun import onboarding
from verrun.core import Blocked, VerrunError, check_command, check_programs, quality_checks
from verrun.providers import ProcessResult
from verrun.quality import Quality, expected_red, junit, red_command
from verrun.workflow import Workflow

PASSED = '<testsuite name="tests.test_a.A" tests="2" failures="0" errors="0" skipped="0"><testcase name="test_0"/><testcase name="test_1"/></testsuite>'
EMPTY = '<testsuite name="tests.test_a.A" tests="0" failures="0" errors="0" skipped="0"/>'
MARKER = "[F001 regression]"


def python_project():
    """[quality] of a project that has neither Maven nor Java: one test run, with pytest writing the report."""
    return {"diff": ["git", "diff", "--check"], "build_directories": ["build"],
            "red": {"argv": ["python3", "-m", "pytest", "{test_file}", "--junitxml=build/red.xml"],
                    "reports": "build/red.xml"},
            "checks": [{"name": "TESTS", "argv": ["python3", "-m", "pytest", "--junitxml=build/tests.xml"],
                        "reports": {"tests": "build/tests.xml"}}]}


def maven_project():
    return copy.deepcopy({key: value for key, value in legacy.CFG["quality"].items() if key != "java_versions"})


class ContractTest(unittest.TestCase):
    """What [quality] may say. Every refusal is made when the settings are read, before anything runs."""

    def refused(self, message, change, quality=None):
        quality = quality or maven_project()
        change(quality)
        with self.assertRaisesRegex(VerrunError, message):
            quality_checks(quality)

    def test_the_projects_own_settings_and_a_project_without_java_are_both_accepted(self):
        self.assertEqual([check["name"] for check in quality_checks(maven_project())],
                         ["MAVEN-JAVA-21", "CONSUMERS", "MAVEN-JAVA-11"])
        self.assertEqual([check["name"] for check in quality_checks(python_project())], ["TESTS"])

    def test_the_settings_from_before_configured_checks_are_refused_with_what_replaced_them(self):
        for key, value in (("reactor", ["mvn", "verify"]), ("consumer", ["x.sh"]), ("java_versions", [21]),
                           ("consumer_java", 21)):
            with self.subTest(key):
                self.refused(rf"Remove {key} from \[quality\]: .*\[\[quality.checks\]\]",
                             lambda quality: quality.update({key: value}))

    def test_a_command_is_a_list_of_arguments_and_never_a_shell_line(self):
        for argv in ("mvn clean verify", [], ["mvn", 3], ["-rf"], ["mvn", ""]):
            with self.subTest(argv):
                self.refused("argv is a program and its arguments", lambda q: q["checks"][0].update(argv=argv))

    def test_a_script_a_check_starts_is_a_file_of_the_repository(self):
        for program in ("/usr/local/bin/build.sh", "../other/build.sh", "scripts/../../build.sh"):
            with self.subTest(program):
                self.refused("Invalid repository path", lambda q: q["checks"][1].update(argv=[program]))

    def test_reports_are_named_files_inside_the_repository(self):
        for path in ("/tmp/reports/TEST-*.xml", "../reports/TEST-*.xml", "target/*/TEST-*.xml", "target/TEST-?.xml"):
            with self.subTest(path):
                self.refused("invalid report path", lambda q: q["checks"][0].update(reports={"all": path}))
        self.refused("reports names each group", lambda q: q["checks"][0].update(reports={}))
        self.refused("reports names each group", lambda q: q["checks"][0].update(reports="target/TEST-*.xml"))

    def test_a_check_cannot_be_declared_twice_or_take_a_name_the_controller_uses(self):
        self.refused("Invalid or repeated check name", lambda q: q["checks"].append(dict(q["checks"][0])))
        for name in ("DIFF-1", "MAVEN-RED", "MAVEN-JAVA-21-BASELINE", "lower", "WITH SPACE"):
            with self.subTest(name):
                self.refused("Invalid or repeated check name", lambda q: q["checks"][2].update(name=name))

    def test_two_checks_cannot_overwrite_one_baseline_inventory(self):
        quality = python_project()
        unit = dict(quality["checks"][0], name="UNIT", reports={"JVM-core": "build/unit.xml"})
        other = dict(unit, name="UNIT-JVM", reports={"core": "build/other.xml"})
        for checks in ([unit, other], [other, unit], [unit, dict(other, needs="UNIT")]):
            with self.subTest(checks=checks):
                with self.assertRaises(Blocked) as error:
                    quality_checks(dict(quality, checks=checks))
                for group in ("UNIT/JVM-core", "UNIT-JVM/core"):
                    self.assertIn(group, str(error.exception))
        separate = [dict(unit, reports={"core": "build/unit.xml"}), other]
        self.assertEqual(quality_checks(dict(quality, checks=separate)), separate)

    def test_group_directories_are_distinct_from_diagnostics_and_files_on_case_insensitive_disks(self):
        for extra in ("TESTS", "baseline-tests", "tests.digests.json", "baseline.stdout.log"):
            with self.subTest(label=extra):
                self.refused("evidence path", lambda q: q["checks"][0]["reports"].update({extra: "build/b.xml"}),
                             python_project())
        for name, label in (("BASELINE", "inventory"), ("TARGETED", "green"), ("NEGATIVE", "red")):
            with self.subTest(name=name):
                self.refused("evidence path", lambda q: q["checks"][0].update(name=name, reports={label: "build/b.xml"}),
                             python_project())

    def test_a_check_only_needs_an_earlier_check_on_the_same_jdk(self):
        for needs in ("MAVEN-JAVA-11", "UNKNOWN", "CONSUMERS"):  # a later one, none, itself
            with self.subTest(needs):
                self.refused("needs names an earlier check", lambda q: q["checks"][1].update(needs=needs))
        self.refused("needs names an earlier check", lambda q: q["checks"][1].update(java=11))
        # One level only: a check that needs another cannot itself be needed.
        self.refused("needs names an earlier check", lambda q: q["checks"][2].update(needs="CONSUMERS", java=21))

    def test_a_script_of_the_repository_may_be_named_as_a_shell_names_it(self):
        # Regression: ./gradlew was refused as an invalid repository path, so a wrapper needed ["sh", "gradlew"].
        for script in ("./gradlew", "./scripts/test.sh", "scripts/test.sh"):
            with self.subTest(script):
                quality = python_project()
                quality["checks"][0]["argv"] = [script, "test"]
                quality["red"]["argv"] = [script, "test", "--tests", "{suite}"]
                checks = quality_checks(quality)
                self.assertEqual(checks[0]["argv"][0], script, "the command is started as it was written")
                self.assertEqual(check_programs(quality), [], "a script of the repository is not looked for on PATH")

    def test_a_path_out_of_the_repository_is_refused_behind_a_leading_dot_slash_too(self):
        for program in ("./../tool", "../tool", "/bin/tool", "./.git/hooks/tool", "./.env", "./.envrc", "./a/../tool",
                        ".//tool", "././tool", "./a/./tool", "./", "./.", "./..", "./a\\tool"):
            with self.subTest(program):
                with self.assertRaisesRegex(VerrunError, "Invalid repository path"):
                    check_command("TESTS", {"argv": [program]})

    def test_unknown_options_and_tools_are_refused(self):
        self.refused(r"Unsupported \[quality\] options: shell", lambda q: q.update(shell=True))
        self.refused("A check has name and argv", lambda q: q["checks"][0].update(shell=True))
        self.refused("uses can name maven", lambda q: q["checks"][0].update(uses=["gradle"]))
        self.refused("when can only be", lambda q: q["checks"][1].update(when="never"))
        self.refused("Configure at least one check", lambda q: q.update(checks=[]))

    def test_the_red_command_takes_only_the_placeholders_the_controller_fills_in(self):
        self.refused("argv may only use", lambda q: q["red"]["argv"].append("--branch={branch}"))
        self.refused("invalid report path", lambda q: q["red"].update(reports="{home}/red.xml"))
        self.refused(r"\{module\} needs the module folders", lambda q: q.pop("modules"))
        self.refused(r"\[quality.red\] has argv and reports", lambda q: q.pop("red"))
        self.refused("exit_code is the code", lambda q: q["red"].update(exit_code=0))

    def test_build_folders_are_plain_folder_names(self):
        for folders in ("build", ["build/classes"], ["*"], [".."], [".git"], ["build", "build"], [""]):
            with self.subTest(folders):
                self.refused("build_directories lists folder names",
                             lambda q: q.update(build_directories=folders), python_project())

    def test_a_report_is_build_output_and_two_groups_never_name_the_same_files(self):
        # Outside a build folder a report could be a file of the task, and one left behind could not be removed.
        self.refused("is not inside a folder listed in build_directories",
                     lambda q: q["checks"][0].update(reports={"tests": "reports/tests.xml"}), python_project())
        self.refused("is not inside a folder listed in build_directories",
                     lambda q: q.pop("build_directories"), python_project())
        self.refused("is not inside a folder listed in build_directories",
                     lambda q: q["red"].update(reports="{module}/reports/TEST-*.xml"))
        self.refused("two groups of reports name the same files",
                     lambda q: q["checks"][0]["reports"].update(again="build/tests.xml"), python_project())

    def test_doctor_looks_for_the_programs_the_checks_start_by_name(self):
        self.assertEqual(check_programs(maven_project()), ["mvn"], "the consumer script is a file of the repository")
        self.assertEqual(check_programs(python_project()), ["python3"])


class ReportTest(unittest.TestCase):
    def read(self, *documents):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for number, document in enumerate(documents):
                paths.append(Path(folder) / f"report-{number}.xml")
                paths[-1].write_text(document)
            return junit(paths)

    def test_several_suites_under_one_root_are_read_as_pytest_jest_and_go_write_them(self):
        counts, failures = self.read(
            '<testsuites tests="5"><testsuite name="a" tests="2" failures="1" errors="0" skipped="0">'
            '<testcase name="one"/><testcase name="two"><failure type="AssertionError" message="no"/></testcase>'
            '</testsuite><testsuite name="b" tests="3" failures="0" errors="1" skipped="1">'
            '<testcase classname="b.C"><error type="ImportError" message="gone"/></testcase>'
            '<testcase name="skip"><skipped/></testcase><testcase name="pass"/></testsuite></testsuites>')
        self.assertEqual(counts, {"tests": 5, "failures": 1, "errors": 1, "skipped": 1},
                         "the suites and root totals agree")
        self.assertEqual([(f["suite"], f["test"], f["kind"], f["type"]) for f in failures],
                         [("a", "two", "failure", "AssertionError"), ("b", "b.C", "error", "ImportError")])

    def test_a_single_suite_is_read_as_before(self):
        self.assertEqual(self.read(PASSED, PASSED)[0], {"tests": 4, "failures": 0, "errors": 0, "skipped": 0})

    def test_a_writer_that_leaves_out_the_skipped_count_still_has_its_skipped_tests_counted(self):
        counts, _ = self.read('<testsuite name="a" tests="2" failures="0" errors="0"><testcase name="one"/>'
                              '<testcase name="two"><skipped/></testcase></testsuite>')
        self.assertEqual(counts["skipped"], 1)

    def test_what_cannot_be_counted_once_is_refused(self):
        for document in ('<report tests="1"/>',
                         '<testsuites><testsuite name="a" tests="1" failures="0" errors="0">'
                         '<testsuite name="b" tests="1" failures="0" errors="0"/></testsuite></testsuites>'):
            with self.subTest(document), self.assertRaisesRegex(Blocked, "Unexpected JUnit XML"):
                self.read(document)
        with self.assertRaisesRegex(Blocked, "Missing tests counter"):
            self.read('<testsuite name="a" failures="0" errors="0"/>')


class Runs(unittest.TestCase):
    """Quality with the process runner replaced: each started program may write files, then gets this result."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        (self.work / "candidate").mkdir()
        self.started, self.environments = [], []

    def quality(self, settings, writes, code=0, output=""):
        cfg = {"quality": {"build_directories": [], **settings,
                           "java_versions": [c["java"] for c in settings["checks"] if "java" in c]},
               "verrun": {"timeout_seconds": 60, "heartbeat_seconds": 15}}

        def run(argv, cwd, **options):
            self.started.append(list(argv))
            self.environments.append(options["env"])
            for name, document in (writes(argv) or {}).items():
                (Path(cwd) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(cwd) / name).write_text(document)
            return ProcessResult(argv, 0, 0.0, "", "") if argv[0] == "git" else ProcessResult(argv, code, 1.0, output, "")
        return cfg, run

    def green(self, settings, writes, code=0, output="", task=None, runtimes=None):
        cfg, run = self.quality(settings, writes, code, output)
        with patch("verrun.quality.run_process", side_effect=run), \
                patch("verrun.quality.java_runtimes", return_value=runtimes or {}), redirect_stdout(StringIO()):
            return Quality(cfg).green(task or {"production_changed": True, "test_files": ["tests/test_a.py"]},
                                      self.work / "candidate", self.work / "evidence", self.work / "before",
                                      {"src/a.py": "edited"})


class OtherProjectTest(Runs):
    """A Python project goes through the same runner as a Maven project, with no Maven and no JDK."""

    def test_green_runs_the_configured_command_and_reads_its_report(self):
        records = self.green(python_project(), lambda argv: {"build/tests.xml": PASSED} if argv[0] == "python3" else None)
        self.assertEqual([(r["gate"], r["passed"]) for r in records], [("DIFF-1", True), ("TESTS", True)])
        tests = records[1]
        self.assertEqual((tests["tests"], tests["reports"]["tests"]["tests"], tests["jdk"], tests["maven"]),
                         (2, 2, None, None))
        self.assertEqual({argv[0] for argv in self.started}, {"git", "python3"}, "nothing but what the project named")
        self.assertFalse(any("MAVEN_ARGS" in env or "MAVEN_SKIP_RC" in env for env in self.environments),
                         "no Maven settings for a check that does not use Maven")
        self.assertTrue((self.work / "evidence/TESTS-tests/tests.xml").is_file(), "the report is kept as evidence")

    def test_a_run_that_reports_no_test_never_passes(self):
        for name, written in (("no report", {}), ("an empty suite", {"build/tests.xml": EMPTY})):
            with self.subTest(name):
                records = self.green(python_project(), lambda argv: written if argv[0] == "python3" else None)
                self.assertEqual((records[1]["passed"], records[1]["exit_code"], records[1]["tests"]), (False, 0, 0))

    def test_every_group_of_reports_must_have_run_a_test(self):
        settings = python_project()
        settings["checks"][0]["reports"]["integration"] = "build/integration.xml"
        records = self.green(settings, lambda argv: {"build/tests.xml": PASSED} if argv[0] == "python3" else None)
        self.assertEqual((records[1]["passed"], records[1]["tests"], records[1]["reports"]["integration"]["tests"]),
                         (False, 2, 0), "the group that ran tests does not cover for the one that ran none")

    def test_a_failing_check_stops_the_checks_after_it(self):
        settings = python_project()
        settings["checks"].append({"name": "LINT", "argv": ["ruff", "check"], "reports": {"lint": "build/lint.xml"}})
        records = self.green(settings, lambda argv: {"build/tests.xml": PASSED}, code=1)
        self.assertEqual([(r["gate"], r["passed"], r.get("reason")) for r in records[1:]],
                         [("TESTS", False, None), ("LINT", False, "TESTS failed first")])
        self.assertNotIn(["ruff", "check"], self.started)

    def test_red_fills_in_the_tasks_test_and_needs_no_failure_type_or_build_tool_text(self):
        failed = ('<testsuites><testsuite name="tests.test_a" tests="2" failures="1" errors="0" skipped="0">'
                  '<testcase name="kept"/><testcase name="fixed"><failure message="AssertionError: '
                  f'{MARKER} expected 1"/></testcase></testsuite></testsuites>')
        task = {"test_files": ["tests/test_a.py"], "red_suite": "tests.test_a", "red_marker": MARKER}
        cfg, run = self.quality(python_project(), lambda argv: {"build/red.xml": failed}, code=1)
        with patch("verrun.quality.run_process", side_effect=run), redirect_stdout(StringIO()):
            record, = Quality(cfg).red(task, self.work / "candidate", self.work / "evidence")
        self.assertEqual(self.started, [["python3", "-m", "pytest", "tests/test_a.py", "--junitxml=build/red.xml"]])
        self.assertEqual((record["gate"], record["passed"], record["assertions"]), ("TEST-RED", True, ["fixed"]))

    def test_red_is_still_only_an_assertion_failure_that_carries_the_marker(self):
        rule = python_project()["red"]
        task = {"red_suite": "tests.test_a", "red_marker": MARKER}
        counts = {"tests": 2, "failures": 1, "errors": 0, "skipped": 0}
        failure = {"suite": "tests.test_a", "test": "fixed", "kind": "failure", "type": "", "message": MARKER}
        run = ProcessResult([], 1, 0, "", "")
        self.assertTrue(expected_red(run, counts, [failure], task, rule))
        for name, arguments in (
                ("the command passed", (ProcessResult([], 0, 0, "", ""), counts, [failure])),
                ("another exit code", (ProcessResult([], 2, 0, "", ""), counts, [failure])),
                ("an error", (run, {**counts, "failures": 0, "errors": 1}, [{**failure, "kind": "error"}])),
                ("no marker", (run, counts, [{**failure, "message": "expected 1"}])),
                ("another suite", (run, counts, [{**failure, "suite": "tests.test_b"}])),
                ("every test failed", (run, {**counts, "tests": 1}, [failure])),
                ("a skipped test", (run, {**counts, "skipped": 1}, [failure]))):
            with self.subTest(name):
                self.assertFalse(expected_red(*arguments, task, rule))

    def new_red_file(self):
        """A RED file that is new in the task: two tests, both failing on a marked assertion in its suite."""
        task = {"red_suite": "tests.test_a", "red_marker": MARKER, "red_file_new": True}
        counts = {"tests": 2, "failures": 2, "errors": 0, "skipped": 0}
        failures = [{"suite": "tests.test_a", "test": name, "kind": "failure", "type": "",
                     "message": f"{MARKER} {name}"} for name in ("first", "second")]
        return task, counts, failures

    def test_red_accepts_a_new_red_file_whose_tests_all_fail_on_the_marker(self):
        task, counts, failures = self.new_red_file()
        self.assertTrue(expected_red(ProcessResult([], 1, 0, "", ""), counts, failures, task, python_project()["red"]),
                        "[F013 regression] every test of a RED file that is new in the task may fail")

    def test_a_red_file_from_the_baseline_still_needs_one_of_its_tests_to_pass(self):
        task, counts, failures = self.new_red_file()
        rule, run = python_project()["red"], ProcessResult([], 1, 0, "", "")
        for name, known in (("nothing known about the file", {k: v for k, v in task.items() if k != "red_file_new"}),
                            ("the file is in the baseline", {**task, "red_file_new": False}),
                            ("not a plain yes", {**task, "red_file_new": "yes"})):
            with self.subTest(name):
                self.assertFalse(expected_red(run, counts, failures, known, rule), f"{name}: every test failed")
        self.assertTrue(expected_red(run, {**counts, "tests": 3}, failures, {**task, "red_file_new": False}, rule),
                        "one test passed, as RED has always accepted")

    def test_a_new_red_file_is_still_held_to_every_other_condition_of_red(self):
        task, counts, failures = self.new_red_file()
        rule, run = python_project()["red"], ProcessResult([], 1, 0, "", "")
        first, second = failures
        for name, arguments in (
                ("the command passed", (ProcessResult([], 0, 0, "", ""), counts, failures, rule)),
                ("another exit code", (ProcessResult([], 2, 0, "", ""), counts, failures, rule)),
                ("an error", (run, {**counts, "failures": 1, "errors": 1}, [first, {**second, "kind": "error"}], rule)),
                ("a skipped test", (run, {**counts, "tests": 3, "skipped": 1}, failures, rule)),
                ("no marker", (run, counts, [first, {**second, "message": "expected 2"}], rule)),
                ("another suite", (run, counts, [first, {**second, "suite": "tests.test_b"}], rule)),
                ("the same test name twice", (run, counts, [first, {**second, "test": "first"}], rule)),
                ("no test ran", (run, {**counts, "tests": 0, "failures": 0}, [], rule)),
                ("a failure type the project does not count",
                 (run, counts, failures, {**rule, "failure_types": ["AssertionError"]})),
                ("output the project requires is missing",
                 (run, counts, failures, {**rule, "output": ["BUILD FAILURE"]}))):
            with self.subTest(name):
                *rest, used = arguments
                self.assertFalse(expected_red(*rest, task, used), f"{name}: a new RED file is no exception")

    def test_red_records_a_pass_for_a_new_red_file_whose_tests_all_fail(self):
        failed = ('<testsuite name="tests.test_a" tests="2" failures="2" errors="0" skipped="0">'
                  f'<testcase name="first"><failure message="AssertionError: {MARKER} expected 1"/></testcase>'
                  f'<testcase name="second"><failure message="AssertionError: {MARKER} expected 2"/></testcase>'
                  '</testsuite>')
        task = {"test_files": ["tests/test_a.py"], "red_suite": "tests.test_a", "red_marker": MARKER,
                "red_file_new": True}
        cfg, run = self.quality(python_project(), lambda argv: {"build/red.xml": failed}, code=1)
        with patch("verrun.quality.run_process", side_effect=run), redirect_stdout(StringIO()):
            record, = Quality(cfg).red(task, self.work / "candidate", self.work / "evidence")
        self.assertEqual((record["tests"], record["failures"], record["assertions"]), (2, 2, ["first", "second"]))
        self.assertTrue(record["passed"], "[F013 regression] a new RED file whose tests all failed was rejected")

    def test_the_red_command_of_the_maven_project_is_the_one_the_controller_built_before(self):
        task = {"test_files": ["shop-dsl/src/test/kotlin/com/example/shop/dsl/DslTest.kt"],
                "red_suite": "com.example.shop.dsl.DslTest"}
        self.assertEqual(red_command(task, legacy.CFG["quality"]["red"]),
                         (["mvn", "-B", "-ntp", "-pl", "shop-dsl", "clean", "test", "-Dtest=DslTest"],
                          "shop-dsl/target/surefire-reports/TEST-*.xml"))


class ReportIntegrityTest(Runs):
    """What is read as evidence was written by the command that just ran, inside the workspace, and once."""

    def project(self):
        """A packaging check, and tests that use the package: they share its folder and its build output."""
        settings = python_project()
        settings["checks"] = [
            {"name": "PACKAGE", "argv": ["python3", "-m", "build"], "reports": {"package": "build/package.xml"}},
            {"name": "INSTALLED", "argv": ["pytest"], "needs": "PACKAGE", "reports": {"tests": "build/*.xml"}}]
        return settings

    def test_a_report_the_earlier_check_left_behind_is_not_read_as_this_checks_result(self):
        # INSTALLED shares the folder with PACKAGE and writes nothing: PACKAGE's report matches its pattern.
        records = self.green(self.project(), lambda argv: {"build/package.xml": PASSED} if argv[0] == "python3" else None)
        self.assertEqual([(r["gate"], r["passed"], r.get("tests")) for r in records[1:]],
                         [("PACKAGE", True, 2), ("INSTALLED", False, 0)])
        self.assertTrue((self.work / "evidence/PACKAGE-package/package.xml").is_file(), "its evidence was kept first")

    def test_a_report_from_before_the_run_is_removed_before_the_command_starts(self):
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/tests.xml").write_text(PASSED)
        records = self.green(python_project(), lambda argv: None)  # the command writes no report
        self.assertEqual((records[1]["passed"], records[1]["tests"]), (False, 0))

    def test_red_does_not_read_a_report_from_before_its_run(self):
        failed = ('<testsuite name="tests.test_a" tests="2" failures="1" errors="0" skipped="0"><testcase name="kept"/>'
                  f'<testcase name="fixed"><failure message="{MARKER}"/></testcase></testsuite>')
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/red.xml").write_text(failed)
        task = {"test_files": ["tests/test_a.py"], "red_suite": "tests.test_a", "red_marker": MARKER}
        cfg, run = self.quality(python_project(), lambda argv: None, code=1)
        with patch("verrun.quality.run_process", side_effect=run), redirect_stdout(StringIO()):
            record, = Quality(cfg).red(task, self.work / "candidate", self.work / "evidence")
        self.assertEqual((record["passed"], record["tests"]), (False, 0))

    def test_a_report_that_is_a_link_or_sits_behind_one_is_refused_and_nothing_outside_is_touched(self):
        outside = self.work / "outside"
        outside.mkdir()
        (outside / "tests.xml").write_text(PASSED)

        def link_to_file(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").mkdir(exist_ok=True)
                (self.work / "candidate/build/tests.xml").symlink_to(outside / "tests.xml")

        def link_to_folder(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").symlink_to(outside, target_is_directory=True)
        inside = self.work / "candidate/src"
        inside.mkdir()
        (inside / "tests.xml").write_text(PASSED)  # a file of the task that happens to look like a report

        def link_inside_to_file(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").mkdir(exist_ok=True)
                (self.work / "candidate/build/tests.xml").symlink_to(inside / "tests.xml")

        def link_inside_to_folder(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").symlink_to(inside, target_is_directory=True)
        for name, writes in (("the report is a link out", link_to_file), ("its folder is a link out", link_to_folder),
                             ("the report is a link to a source file", link_inside_to_file),
                             ("its folder is a link to a source folder", link_inside_to_folder)):
            with self.subTest(name):
                with self.assertRaisesRegex(Blocked, "is a link or is reached through one"):
                    self.green({**python_project(), "build_directories": ["build", "src"]}, writes)
                self.assertEqual((outside / "tests.xml").read_text(), PASSED, "the file outside is still there")
                self.assertEqual((inside / "tests.xml").read_text(), PASSED, "and so is the file of the task")
                for left in (self.work / "candidate/build/tests.xml", self.work / "candidate/build"):
                    if left.is_symlink():
                        left.unlink()
                if (self.work / "candidate/build").is_dir():
                    (self.work / "candidate/build").rmdir()

    def test_a_link_left_where_a_report_goes_stops_the_check_before_anything_is_removed(self):
        outside = self.work / "outside.xml"
        outside.write_text(PASSED)
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/tests.xml").symlink_to(outside)
        with self.assertRaisesRegex(Blocked, "is a link or is reached through one"):
            self.green(python_project(), lambda argv: None)
        self.assertEqual((outside.read_text(), self.started[-1][0]), (PASSED, "git"), "no check started")

    def test_a_task_recorded_before_the_rename_still_gets_its_production_checks(self):
        settings = python_project()
        settings["checks"].append({"name": "PACKAGED", "argv": ["python3", "-m", "build"], "when": "production",
                                   "reports": {"package": "build/package.xml"}})
        writes = lambda argv: {"build/tests.xml": PASSED, "build/package.xml": PASSED} if argv[0] == "python3" else None
        for task, expected in (({"consumer_required": True}, ["TESTS", "PACKAGED"]), ({"consumer_required": False}, ["TESTS"]),
                               ({"production_changed": True}, ["TESTS", "PACKAGED"]), ({}, ["TESTS"])):
            with self.subTest(task):
                records = self.green(settings, writes, task={**task, "test_files": []})
                self.assertEqual([r["gate"] for r in records[1:]], expected)

    def test_a_file_two_groups_match_is_not_counted_twice(self):
        settings = python_project()
        settings["checks"][0]["reports"] = {"unit": "build/tests.xml", "all": "build/*.xml"}
        with self.assertRaisesRegex(Blocked, "build/tests.xml is counted by two groups of reports"):
            self.green(settings, lambda argv: {"build/tests.xml": PASSED} if argv[0] == "python3" else None)


class BuildFolderTest(Runs):
    """The folders a check may write in are the project's choice, not the name Maven happens to use."""

    def project(self, *folders):
        """A packaging check, then tests that use the package while the lint after them runs in a copy."""
        settings = python_project()
        settings["build_directories"] = list(folders)
        settings["checks"] = [
            {"name": "PACKAGE", "argv": ["python3", "-m", "build"], "reports": {"package": "build/package.xml"}},
            {"name": "INSTALLED", "argv": ["python3", "-m", "pytest"], "needs": "PACKAGE",
             "reports": {"tests": "build/tests.xml"}},
            {"name": "LINT", "argv": ["ruff", "check"], "reports": {"lint": "build/lint.xml"}}]
        return settings

    def writes(self, argv):
        if argv[0] == "ruff":
            return {"build/lint.xml": PASSED, "src/__pycache__/a.pyc": "compiled"}
        return {"build/package.xml": PASSED, "build/tests.xml": PASSED} if argv[0] == "python3" else None

    def test_a_check_may_write_in_the_folders_the_project_lists(self):
        (self.work / "candidate/src").mkdir()
        (self.work / "candidate/src/a.py").write_text("x = 1\n")
        records = self.green(self.project("build", "__pycache__"), self.writes)
        self.assertEqual([(r["gate"], r["passed"]) for r in records[1:]],
                         [("PACKAGE", True), ("INSTALLED", True), ("LINT", True)])

    def test_a_file_left_in_any_other_folder_stops_the_task(self):
        (self.work / "candidate/src").mkdir()
        (self.work / "candidate/src/a.py").write_text("x = 1\n")
        with self.assertRaisesRegex(Blocked, "Quality command wrote files outside build outputs"):
            self.green(self.project("build"), self.writes)  # __pycache__ is not listed

    def test_the_copy_the_later_checks_run_in_starts_without_build_output(self):
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/stale.xml").write_text("old")
        seen = []

        def writes(argv):
            return self.writes(argv)
        cfg, run = self.quality(self.project("build", "__pycache__"), writes)

        def watched(argv, cwd, **options):
            if argv[0] == "ruff":
                seen.append((Path(cwd).parent.name.startswith("other-checks-"), (Path(cwd) / "build/stale.xml").exists()))
            return run(argv, cwd, **options)
        with patch("verrun.quality.run_process", side_effect=watched), \
                patch("verrun.quality.java_runtimes", return_value={}), redirect_stdout(StringIO()):
            Quality(cfg).green({"production_changed": True, "test_files": []}, self.work / "candidate",
                               self.work / "evidence", self.work / "before", {})
        self.assertEqual(seen, [(True, False)], "the lint ran in a copy that held no earlier build output")


class MavenProfileTest(Runs):
    """What the Maven project required before the checks were configuration, it still requires."""

    RUNTIMES = {21: (Path("/fake/21"), "JDK 21"), 11: (Path("/fake/11"), "JDK 11")}
    REJECTION = "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected."

    def writes(self, argv, without=()):
        if argv[0] == "mvn" and "-version" not in argv:
            return {f"{module}/target/surefire-reports/TEST-s.xml": PASSED
                    for module in ("shop-dsl", "shop-functions") if module not in without}
        if argv[0].endswith("test-consumers.sh"):
            return {f"target/consumer-tests/{mode}/surefire-reports/TEST-s.xml": PASSED
                    for mode in ("kotlin19", "kotlin21", "legacy-abi") if mode not in without}

    def run_green(self, without=(), output=REJECTION, **options):
        return self.green(maven_project(), lambda argv: self.writes(argv, without), output=output,
                          runtimes=self.RUNTIMES, **options)

    def test_both_java_versions_both_modules_and_all_three_consumers_are_required(self):
        records = {r["gate"]: r for r in self.run_green()}
        self.assertEqual([name for name in records if not name.startswith("DIFF-")],
                         ["MAVEN-JAVA-21", "CONSUMERS", "MAVEN-JAVA-11"])
        self.assertTrue(all(record["passed"] for record in records.values()))
        self.assertEqual((records["MAVEN-JAVA-21"]["jdk"], records["MAVEN-JAVA-11"]["jdk"]), ("JDK 21", "JDK 11"))
        for name in ("MAVEN-JAVA-21", "MAVEN-JAVA-11"):
            self.assertEqual(sorted(records[name]["reports"]), ["shop-dsl", "shop-functions"])
        self.assertEqual(sorted(records["CONSUMERS"]["reports"]), ["kotlin19", "kotlin21", "legacy-abi"])
        self.assertIs(records["CONSUMERS"]["expected_output"], True)
        self.assertEqual(records["CONSUMERS"]["maven_settings"], "empty user settings")
        self.assertEqual(legacy.CFG["quality"]["build_directories"], ["target"])

    def test_a_module_or_a_consumer_without_a_run_test_fails_its_check(self):
        for missing, gate in (("shop-functions", "MAVEN-JAVA-21"), ("legacy-abi", "CONSUMERS")):
            with self.subTest(missing):
                records = {r["gate"]: r for r in self.run_green(without=(missing,))}
                self.assertFalse(records[gate]["passed"])
                self.assertEqual(records[gate]["reports"][missing]["tests"], 0)

    def test_the_consumer_script_must_say_that_kotlin_1_9_rejected_the_old_metadata(self):
        records = {r["gate"]: r for r in self.run_green(output="all consumers passed")}
        self.assertEqual((records["CONSUMERS"]["passed"], records["CONSUMERS"]["expected_output"]), (False, False))
        self.assertEqual(records["CONSUMERS"]["exit_code"], 0, "its exit code alone is not the evidence")

    def test_consumers_are_not_asked_for_when_no_production_code_changes(self):
        records = self.run_green(task={"production_changed": False, "test_files": [legacy.TEST_PATH]})
        self.assertEqual([r["gate"] for r in records], ["DIFF-1", "MAVEN-JAVA-21", "MAVEN-JAVA-11"])

    def test_a_missing_jdk_is_reported_as_missing_and_fails_green(self):
        records = {r["gate"]: r for r in self.green(maven_project(), self.writes, output=self.REJECTION,
                                                    runtimes={21: self.RUNTIMES[21]})}
        self.assertEqual({key: records["MAVEN-JAVA-11"].get(key) for key in ("passed", "reason", "missing")},
                         {"passed": False, "reason": "Java 11 unavailable", "missing": True})


class RepositoryScriptTest(unittest.TestCase):
    """One real start: the script is found from the folder the check runs in, under the name the project wrote."""

    def test_a_script_named_with_dot_slash_is_started_in_the_copy_and_its_report_is_read(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "candidate"
            work.mkdir()
            script = work / "build-check"
            script.write_text("#!/bin/sh\nmkdir -p out\nprintf '%s' \"$1\" > out/tests.xml\n")
            os.chmod(script, 0o755)
            quality = {"diff": ["git", "diff", "--check"], "build_directories": ["out"],
                       "red": {"argv": ["./build-check", PASSED], "reports": "out/red.xml"},
                       "checks": [{"name": "TESTS", "argv": ["./build-check", PASSED],
                                   "reports": {"tests": "out/tests.xml"}}]}
            checks = quality_checks(quality)
            cfg = {"quality": {**quality, "java_versions": []}, "verrun": {"timeout_seconds": 60, "heartbeat_seconds": 15}}
            with redirect_stdout(StringIO()):
                evidence = Path(folder) / "evidence"
                evidence.mkdir()
                record = Quality(cfg).check(checks[0], work, evidence, None)
        self.assertEqual((record["command"], record["exit_code"], record["passed"], record["tests"]),
                         (["./build-check", PASSED], 0, True, 2))


# What Maven 3.9.11 printed, offline, for a dependency, a plugin, a parent POM and a test provider it could not
# fetch. The paths are shortened; the lines are Maven's.
HELP = ("[ERROR] -> [Help 1]\n[ERROR] \n[ERROR] To see the full stack trace of the errors, re-run Maven with the -e "
        "switch.\n[ERROR] Re-run Maven using the -X switch to enable full debug logging.\n[ERROR] \n[ERROR] For more "
        "information about the errors and possible solutions, please read the following articles:\n"
        "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/")
OFFLINE = "Cannot access central (https://repo.maven.apache.org/maven2) in offline mode and the artifact"
NOT_FETCHED = {
    "a dependency": (
        "[ERROR] Failed to execute goal on project shop: Could not resolve dependencies for project x:shop:jar:1\n"
        "[ERROR] dependency: no.such.group:missing:jar:9.9 (compile)\n"
        f"[ERROR] \t{OFFLINE} no.such.group:missing:jar:9.9 has not been downloaded from it before.\n"
        + HELP + "DependencyResolutionException\n"),
    "a plugin": (
        "[ERROR] Plugin no.such.group:missing-maven-plugin:9.9 or one of its dependencies could not be resolved:\n"
        f"[ERROR] \t{OFFLINE} no.such.group:missing-maven-plugin:jar:9.9 has not been downloaded from it before.\n"
        + HELP + "PluginResolutionException\n"),
    "a parent POM": (
        "[ERROR] [ERROR] Some problems were encountered while processing the POMs:\n"
        "[FATAL] Non-resolvable parent POM for no.such.group:shop:9.9: The following artifacts could not be resolved: "
        f"no.such.group:missing-parent:pom:9.9 (absent): {OFFLINE} no.such.group:missing-parent:pom:9.9 has not been "
        "downloaded from it before. and 'parent.relativePath' points at wrong local POM @ line 2, column 9\n @ \n"
        "[ERROR] The build could not read 1 project -> [Help 1]\n[ERROR]   \n"
        "[ERROR]   The project no.such.group:shop:9.9 (/work/pom.xml) has 1 error\n"
        "[ERROR]     Non-resolvable parent POM for no.such.group:shop:9.9: The following artifacts could not be "
        f"resolved: no.such.group:missing-parent:pom:9.9 (absent): {OFFLINE} no.such.group:missing-parent:pom:9.9 "
        "has not been downloaded from it before. -> [Help 2]\n[ERROR] \n"
        "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/ProjectBuildingException\n"
        "[ERROR] [Help 2] http://cwiki.apache.org/confluence/display/MAVEN/UnresolvableModelException\n"),
    "the test provider of Surefire": (
        "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.3:test (default-test) on "
        "project shop: The following artifacts could not be resolved: org.apache.maven.surefire:"
        f"surefire-junit-platform:jar:3.5.3 (absent): {OFFLINE} org.apache.maven.surefire:surefire-junit-platform:"
        "jar:3.5.3 has not been downloaded from it before. -> [Help 1]\n" + HELP + "MojoExecutionException\n"),
    # As a project that sets -Dstyle.color=always in .mvn/maven.config gets it: captured by the reviewer.
    "a plugin, in colour": (
        "[\x1b[1;31mERROR\x1b[m] Plugin org.apache.maven.plugins:maven-resources-plugin:3.3.1 or one of its "
        "dependencies could not be resolved:\n[\x1b[1;31mERROR\x1b[m] \x1b[1;31m\x1b[m\n"
        "[\x1b[1;31mERROR\x1b[m] \x1b[1m[Help 1]\x1b[m http://cwiki.apache.org/confluence/display/MAVEN/"
        "PluginResolutionException\n"),
    # The two below are written after the form of the lines above: not captured from a run.
    "a transfer inside a goal": (
        "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.3:test (default-test) on "
        "project shop: Unable to generate classpath: Could not transfer artifact org.apache.maven.surefire:"
        "surefire-junit-platform:jar:3.5.3 from/to central (https://repo.maven.apache.org/maven2): Operation not "
        "permitted -> [Help 1]\n" + HELP + "MojoExecutionException\n"),
    "a transfer that the network refused": (
        "[ERROR] Failed to execute goal on project shop: Could not resolve dependencies for project x:shop:jar:1: "
        "Could not transfer artifact org.acme:tool:jar:1 from/to central (https://repo.maven.apache.org/maven2): "
        "Operation not permitted -> [Help 1]\n" + HELP + "DependencyResolutionException\n"),
}
# What a failed test leaves in the same output. The last block is Surefire's, as a pilot run printed it.
TESTS_FAILED = (
    "[ERROR] Tests run: 7, Failures: 0, Errors: 1, Skipped: 0\n[INFO] \n"
    "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.3:test (default-test) on "
    "project shop: There are test failures.\n[ERROR] \n"
    "[ERROR] See /work/target/surefire-reports for the individual test results.\n" + HELP + "MojoFailureException\n")
FOR_A_WRITER = {
    "a Spring placeholder that is not set": (
        "java.lang.IllegalStateException: Failed to load ApplicationContext\nCaused by: java.lang."
        "IllegalArgumentException: Could not resolve placeholder 'shop.rate' in value \"${shop.rate}\"\n"
        "[ERROR]   ShopTest.rate » IllegalState Failed to load ApplicationContext\n" + TESTS_FAILED),
    "a host a test could not look up": (
        "java.net.UnknownHostException: api.example.test: nodename nor servname provided, or not known\n"
        "\tat java.base/java.net.InetAddress.getAllByName(InetAddress.java:1385)\n"
        "[ERROR]   ClientTest.fetches:31 » UnknownHost api.example.test\n" + TESTS_FAILED),
    "a socket a test could not open": (
        "java.net.SocketException: Operation not permitted\n"
        "[ERROR]   ServerTest.listens:12 » Socket Operation not permitted\n" + TESTS_FAILED),
    "a test whose own message speaks of artifacts": (
        "[ERROR]   ResolverTest.missing:21 » IllegalState Could not find artifact org.acme:tool:jar:1 in mirror\n"
        "[ERROR]   ResolverTest.plugin:30 expected PluginResolutionException but Could not transfer artifact x\n"
        + TESTS_FAILED),
    "a test that prints the address of Maven's help page": (
        "INFO docs: see [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/PluginResolutionException\n"
        "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/DependencyResolutionException is what "
        "ResolverTest.explains:9 expected\n" + TESTS_FAILED),
    "a class path that was asked for too early": (
        "[ERROR] Failed to execute goal org.acme:tool-maven-plugin:1.0:run (default) on project shop: "
        "Execution default of goal org.acme:tool-maven-plugin:1.0:run failed\n"
        + HELP + "DependencyResolutionRequiredException\n"),
    "a compilation error beside a log line of a passing test": (
        "WARN lookup failed: java.net.UnknownHostException: metrics.internal\n[INFO] Tests run: 3, Failures: 0\n"
        "[ERROR] COMPILATION ERROR : \n[ERROR] /work/src/main/java/A.java:[3,9] cannot find symbol\n"
        "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:3.14.0:compile "
        "(default-compile) on project shop-web: Compilation failure\n" + HELP + "MojoFailureException\n"),
}


class EnvironmentFailureTest(Runs):
    """A failed check stops for the owner as an environment failure only when Maven itself could not fetch an
    artifact. Everything else that fails is a failure a writer may be asked to correct."""

    def record(self, output, code=1, uses=("maven",)):
        cfg, run = self.quality(maven_project(), lambda argv: None, code, output)
        (self.work / "evidence").mkdir(exist_ok=True)
        with patch("verrun.quality.run_process", side_effect=run), redirect_stdout(StringIO()):
            return Quality(cfg).process(["mvn", "-B", "verify"], self.work / "candidate", self.work / "evidence",
                                        "MAVEN-JAVA-21", uses=uses)[1]

    def test_an_artifact_maven_could_not_fetch_is_an_environment_failure(self):
        for what, output in NOT_FETCHED.items():
            with self.subTest(what):
                self.assertTrue(self.record("[INFO] Scanning for projects...\n" + output).get("environment_failure"),
                                f"{what} that Maven could not fetch stops for the owner, not for a writer")

    def test_what_a_test_or_the_application_prints_is_not_an_environment_failure(self):
        # Regression: these words anywhere in the output sent a failed test to the owner as a blocked environment.
        for what, output in FOR_A_WRITER.items():
            with self.subTest(what):
                self.assertNotIn("environment_failure", self.record(output), f"{what} is a failure for a writer")

    def test_a_line_on_standard_error_is_read_from_its_own_start(self):
        cfg, run = self.quality(maven_project(), lambda argv: None)
        (self.work / "evidence").mkdir(exist_ok=True)
        split = lambda argv, cwd, **options: ProcessResult(argv, 0 if "-version" in argv else 1, 1.0, "[INFO] BUILD",
                                                           NOT_FETCHED["a plugin"])
        with patch("verrun.quality.run_process", side_effect=split), redirect_stdout(StringIO()):
            record = Quality(cfg).process(["mvn", "-B", "verify"], self.work / "candidate", self.work / "evidence",
                                          "MAVEN-JAVA-21", uses=("maven",))[1]
        self.assertTrue(record.get("environment_failure"))

    def test_a_passed_command_and_a_command_without_maven_are_never_an_environment_failure(self):
        output = NOT_FETCHED["a dependency"]
        self.assertNotIn("environment_failure", self.record(output, code=0))
        self.assertNotIn("environment_failure", self.record(output, uses=()))


class EvidenceTest(unittest.TestCase):
    """The summary of a passed GREEN holds a real record to what its check is configured to prove."""

    def line(self, record):
        return Workflow.gate_line(SimpleNamespace(cfg=legacy.CFG), record, True)

    def consumers(self, **changes):
        groups = {mode: {"tests": 3} for mode in ("kotlin19", "kotlin21", "legacy-abi")}
        return {"gate": "CONSUMERS", "passed": True, "tests": 9, "reports": groups, "expected_output": True, **changes}

    def test_a_complete_record_is_summarised_with_its_groups(self):
        self.assertEqual(self.line(self.consumers()), "CONSUMERS · passed · 9 tests, 0 failed · kotlin19 3 tests · "
                                                      "kotlin21 3 tests · legacy-abi 3 tests")

    def test_a_passed_record_that_lacks_what_its_check_must_prove_is_refused(self):
        two = {mode: {"tests": 3} for mode in ("kotlin19", "kotlin21")}
        for name, record in (("a group missing", self.consumers(reports=two)),
                             ("a group without tests", self.consumers(reports={**two, "legacy-abi": {"tests": 0}})),
                             ("the required text missing", self.consumers(expected_output=False)),
                             ("no record of the required text", {k: v for k, v in self.consumers().items()
                                                                 if k != "expected_output"}),
                             ("a failure", self.consumers(failures=1)),
                             ("no reports", {"gate": "MAVEN-JAVA-21", "passed": True, "tests": 5})):
            with self.subTest(name), self.assertRaisesRegex(Blocked, "passed with missing or contradicting evidence"):
                self.line(record)


class SourceInBuildFolderTest(fast.FastFlow):
    """A check may write in a build folder, a copy leaves it out and its reports are removed there before a
    run. So nothing a task reads or changes can live in one: that is refused before the scope is approved,
    and again before a check runs for a scope that was approved under other settings."""

    def settings(self, folders):
        path = self.root / ".verrun/verrun.toml"
        path.write_text(path.read_text().replace('build_directories = ["target"]', f"build_directories = {folders}"))

    def test_a_refinement_whose_files_are_inside_a_build_folder_is_refused(self):
        self.settings('["target", "kotlin"]')
        self.ok("new", "bug", "Keep path encoding stable")
        passing, runs = self.gates.green, []
        self.gates.green = lambda *arguments: runs.append(1) or passing(*arguments)
        code, output = self.cli("refine", "F001")
        self.assertEqual((code, runs), (1, []))
        self.assertIn("is inside a folder listed in build_directories", output)

    GENERATED = "shop-dsl/src/main/kotlin/generated/G.kt"

    def generated(self):
        """A source file no task names, deep inside a folder that build_directories lists by name."""
        self.settings('["target", "generated"]')
        extra = self.root / self.GENERATED
        extra.parent.mkdir(parents=True)
        extra.write_text("generated\n")

    def assert_names_the_file(self, output):
        for part in ("A source file is inside a folder listed in build_directories", self.GENERATED,
                     "has generated in its path", "Rename or move it, or take generated out of build_directories"):
            self.assertIn(part, output, "the file, the folder and what the owner can do")

    def test_a_source_file_outside_the_scope_but_inside_a_build_folder_stops_before_a_check_runs(self):
        # Not a file of the task, so the refinement has nothing to refuse: the workspace itself holds it. The
        # baseline is one an earlier engine took, before the same question was asked where a task starts.
        self.generated()
        with patch("verrun.rules.require_sources_outside_build_folders"):
            self.registered()
        passing, runs = self.gates.green, []
        self.gates.green = lambda *arguments: runs.append(1) or passing(*arguments)
        code, output = self.cli("run", "F001")
        self.assertEqual((code, runs), (1, []))
        self.assert_names_the_file(output)

    def test_a_source_file_inside_a_build_folder_stops_a_task_before_its_first_model_call(self):
        # Regression: the task was refined, its tests written and its code implemented before the first check
        # said that no check could run.
        self.generated()
        self.ok("new", "bug", "Keep path encoding stable")
        code, output = self.cli("refine", "F001")
        self.assertEqual((code, self.stages()), (1, []), "stopped where the task first reads its source: no model call")
        self.assert_names_the_file(output)
        self.assertNotIn("baseline", self.state(), "no baseline is taken of a source no check can run on")

    def test_the_next_command_after_the_early_stop_continues_the_task_once_the_file_is_moved(self):
        # Review finding: a task stopped before its refinement was told to resume, and resume cannot refine.
        self.generated()
        self.terminal = True
        code, output = self.cli("new", "bug", "Keep path encoding stable")
        self.assertEqual((code, self.state()["stage"], self.state().get("resume_stage"), self.stages()),
                         (1, "BLOCKED", "BACKLOG", []))
        self.assertIn("verrun refine F001", output)
        self.assertNotIn("verrun resume F001", output)
        (self.root / self.GENERATED).unlink()
        code, shown = self.cli("status", "F001", "--json")
        step = json.loads(shown)["tasks"][0]["next"]
        self.assertEqual([command.split()[1:3] for command in step["commands"] if " setup" not in command],
                         [["refine", "F001"]], step)
        self.terminal = False
        self.ok("refine", "F001")
        self.assertEqual((self.state()["stage"], self.stages()), ("REFINED", ["refine"]))

    def test_more_files_in_build_folders_are_counted_after_the_first(self):
        from verrun.core import build_folder_problem
        self.assertIsNone(build_folder_problem(["src/a.py", "docs/b.md"], ["build", "out"]))
        self.assertIn("src/build/a.py has build in its path", build_folder_problem(["src/build/a.py"], ["build"]))
        self.assertNotIn("more source file", build_folder_problem(["src/build/a.py"], ["build"]))
        self.assertTrue(build_folder_problem(["src/build/a.py", "out/b.py"], ["build", "out"]).endswith(
            "out/b.py has out in its path, and build_directories names out at any depth. A check may write there "
            "and a copy leaves it out. Rename or move it, or take out out of build_directories in "
            ".verrun/verrun.toml. 1 more source file is in such a folder."))
        self.assertIn("2 more source files are in such a folder.",
                      build_folder_problem(["build/a", "build/b", "build/c"], ["build"]))

    def stopped_by(self, write):
        """A task whose GREEN check did this to the copy it ran in: the two rules verrun check shares."""
        self.registered()
        passing = self.gates.green

        def green(task, work, *rest):
            write(Path(work))
            return passing(task, work, *rest)
        self.gates.green = green
        code, output = self.cli("run", "F001")
        self.assertEqual(code, 1, output)
        return output + self.err.getvalue()

    def test_a_check_that_leaves_a_file_outside_the_build_folders_stops_the_task(self):
        self.assertIn("Quality command wrote files outside build outputs",
                      self.stopped_by(lambda work: (work / "stray.txt").write_text("x")))

    def test_a_check_that_changes_a_source_file_stops_the_task(self):
        self.assertIn("Quality command changed candidate files",
                      self.stopped_by(lambda work: (work / legacy.PROD_PATH).write_text("rewritten by a check\n")))


class NewRedFileFlowTest(fast.FastFlow):
    """The test writer creates the RED file: every test in it is new, so every one of them may fail."""

    PATH = "shop-dsl/src/test/kotlin/NewT.kt"
    TESTS = ('    @Test\n    fun created() = assertEquals("expected", created(), "[F001 regression]")\n\n'
             '    @Test\n    fun named() = assertEquals("expected", named(), "[F001 regression]")\n')

    def red_file(self, existing=None):
        """Scope the task to PATH, let the writer add two tests there and let RED judge their two failures by
        the real rule, with the task the workflow passes. Returns each RED verdict."""
        if existing is not None:
            (self.root / self.PATH).write_text(existing)
            self.git("add", "--", self.PATH)
            self.git("commit", "-qm", "a RED file that is already there")
        self.providers.detail.update(test_files=[self.PATH], red_suite="pkg.NewT")
        writer = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = writer(role, model, prompt, cwd, schema)
            if result.data["stage"] == "tests":
                anchor = "class NewT {\n"
                change = ({"before": anchor, "after": anchor + self.TESTS} if existing is not None else
                          {"before": "", "after": "package pkg\n\n" + anchor + self.TESTS + "}\n"})
                result.data["changes"] = [{"path": self.PATH, **change}]
            return result
        self.providers.invoke = invoke
        verdicts = []

        def red(task, workspace, evidence):
            self.gates.calls.append("red")
            counts = {"tests": 2, "failures": 2, "errors": 0, "skipped": 0}
            failures = [{"suite": "pkg.NewT", "test": name, "kind": "failure", "type": "",
                         "message": f"{task['red_marker']} expected"} for name in ("created", "named")]
            verdicts.append(expected_red(ProcessResult([], 1, 0, "", ""), counts, failures, task,
                                         python_project()["red"]))
            return [{"gate": "RED", "passed": verdicts[-1], "exit_code": 1, **counts, "failure_details": failures,
                     "assertions": ["created", "named"]}]
        self.gates.red = red
        return verdicts

    def test_a_new_red_file_whose_tests_all_fail_reaches_implementation_without_a_test_correction(self):
        verdicts = self.red_file()
        self.registered()
        self.cli("run", "F001")
        self.assertEqual(verdicts[:1], [True], "[F013 regression] RED rejected a new RED file whose tests all failed")
        self.assertEqual(self.stages().count("tests"), 1, "[F013 regression] a test correction was spent")
        self.assertIn("implement", self.stages(), "[F013 regression] the flow did not reach IMPLEMENTATION")

    def test_the_same_run_for_a_red_file_in_the_baseline_is_still_rejected(self):
        verdicts = self.red_file(existing="package pkg\n\nclass NewT {\n}\n")
        self.registered()
        self.cli("run", "F001")
        self.assertEqual(verdicts[:1], [False], "a RED file from the baseline still needs one of its tests to pass")


class DoctorTest(unittest.TestCase):
    def test_doctor_asks_for_the_programs_and_jdks_the_checks_name(self):
        cfg = copy.deepcopy(legacy.CFG)
        cfg["quality"] = {**python_project(), "java_versions": [], "require_all_java_versions": True,
                          "build_directories": ["build"]}
        cfg["quality"]["checks"].append({"name": "LINT", "argv": ["ruff", "check"],
                                         "reports": {"lint": "build/lint.xml"}})
        with tempfile.TemporaryDirectory() as folder, patch("verrun.onboarding.capabilities",
                                                            return_value={"ok": False, "detail": "not installed"}), \
                patch("verrun.onboarding.metadata", return_value=ProcessResult([], 0, 0, "", "")):
            found = onboarding.survey(Path(folder), cfg, {"git": "/bin/git", "python3": "/bin/python3"}.get)
            text = onboarding.doctor_text(Path(folder), found)
        self.assertEqual(found["build"], {"python3": "/bin/python3", "python3 -m pytest": "/bin/python3",
                                          "ruff": None, "java": {}})
        self.assertFalse(onboarding.healthy(found), "a program a check starts is missing")
        self.assertIn("ruff     MISSING · install ruff for the configured check", text)
        self.assertNotIn("mvn", text)
        self.assertIsNone(found["source_problem"], "a folder that is no repository has no source to place wrongly")


class DoctorSourceTest(fast.FastFlow):
    """doctor says that a source file lies where the checks may write, before a task is started."""

    def doctor(self, *flags):
        # doctor reads names from Git and never a file's content: it stays quick in a large repository.
        with patch("verrun.onboarding.capabilities", return_value=("/bin/claude", "1.0")), \
                patch("verrun.onboarding.build_programs", return_value={"mvn": "/bin/mvn"}), \
                patch("verrun.core.read_manifest", side_effect=AssertionError("doctor hashed the source")):
            return self.cli("doctor", *flags)

    def test_doctor_names_a_source_file_inside_a_build_folder_and_is_not_ready(self):
        code, output = self.doctor()
        self.assertNotIn("NOT USABLE", output)
        ready = code
        path = self.root / ".verrun/verrun.toml"
        path.write_text(path.read_text().replace('build_directories = ["target"]',
                                                 'build_directories = ["target", "generated"]'))
        extra = self.root / "shop-dsl/src/main/kotlin/generated/G.kt"
        extra.parent.mkdir(parents=True)
        extra.write_text("generated\n")
        code, output = self.doctor()
        self.assertEqual(code, 1, "no task can be verified, so the project is not ready")
        self.assertIn("NOT USABLE · A source file is inside a folder listed in build_directories: "
                      "shop-dsl/src/main/kotlin/generated/G.kt has generated in its path", " ".join(output.split()))
        self.assertIn("Not ready: a source file is inside a build folder, see Build checks.", output)
        self.assertIn("Move the file or change build_directories, then:", output)
        code, output = self.doctor("--json")
        found = json.loads(output)
        self.assertEqual((code, found["ready"]), (1, False))
        self.assertIn("shop-dsl/src/main/kotlin/generated/G.kt", found["source_problem"])
        extra.unlink()
        code, output = self.doctor()
        self.assertEqual(code, ready, "with the file gone doctor says what it said before")
        self.assertNotIn("NOT USABLE", output)


if __name__ == "__main__":
    unittest.main()
