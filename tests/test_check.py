"""verrun check runs the project's build checks on the working tree, with no model and no task.

The repository is the fixture in fixtures/python-project. Every process is real: Git, python3 and the engine's
unittest runner. A provider that was built or started would fail the test that sees it.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from isolated_git import isolated_git
from verrun import check
from verrun import main as app
from verrun.core import Blocked

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
REPORT = '<testsuite name="extra.Suite" tests="1" failures="0" errors="0" skipped="0"><testcase name="t"/></testsuite>'
FAILING = '\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "sum")\n'


def extra_check(name, code, more="", report=REPORT):
    """A second configured check: a line of Python that writes its own report in the build folder."""
    program = ("import pathlib; pathlib.Path('build').mkdir(exist_ok=True); "
               f"pathlib.Path('build/{name.lower()}.xml').write_text({report!r}); " + code)
    return (f'\n[[quality.checks]]\nname = "{name}"\nargv = ["python3", "-B", "-c", {json.dumps(program)}]\n'
            f'reports = {{ extra = "build/{name.lower()}.xml" }}\n{more}')


class Check(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(isolated_git(Path(folder.name).resolve() / "home"))
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        self.settings = self.root / ".verrun/verrun.toml"

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def configure(self, old, new):
        text = self.settings.read_text()
        self.assertIn(old, text)
        self.settings.write_text(text.replace(old, new))

    def add_check(self, name, code, more="", report=REPORT):
        self.configure("\n[workspace]", extra_check(name, code, more, report) + "\n[workspace]")

    def check(self, *flags):
        """The command as a person runs it. No provider may be built or started, and nothing may be asked."""
        out, err = StringIO(), StringIO()
        never = AssertionError("verrun check called a provider or asked for an answer")
        with patch("verrun.main.Providers", side_effect=never), patch("verrun.providers.Providers.invoke", side_effect=never), \
                patch("verrun.main.terminal_confirm", side_effect=never), \
                patch("verrun.main.model_confirm", side_effect=never), \
                patch("verrun.main.terminal_answer", side_effect=never), redirect_stdout(out), redirect_stderr(err):
            code = app.main(["check", *flags], self.root)
        return code, out.getvalue(), err.getvalue()

    def local(self):
        return sorted(path.relative_to(self.root / ".verrun/local").as_posix()
                      for path in (self.root / ".verrun/local").rglob("*") if path.is_file())


class PassingTest(Check):
    def test_check_omits_tracked_and_untracked_environment_files_in_a_module(self):
        self.configure('prefixes = ["src/", "tests/"]', 'prefixes = ["src/", "tests/", "candidate-match/"]')
        module = self.root / "candidate-match"
        module.mkdir()
        (module / ".env.azure").write_text("synthetic")
        (module / "Main.kt").write_text("class Main")
        self.git("add", "-f", "--", "candidate-match")
        self.git("commit", "-qm", "module with a tracked environment file")
        (module / ".ENV.local").write_text("private")
        (self.root / "tests/test_workspace.py").write_text(
            "import unittest\nfrom pathlib import Path\n"
            "class Workspace(unittest.TestCase):\n"
            "    def test_visible(self):\n"
            "        self.assertEqual([p.name for p in Path('candidate-match').iterdir()], ['Main.kt'])\n")
        before = self.git("status", "--short")
        code, output, err = self.check()
        self.assertEqual(code, 0, output + err)
        self.assertIn("Check passed · 3 tests", output)
        self.assertEqual(self.git("status", "--short"), before)
        self.assertEqual((module / ".env.azure").read_text(), "synthetic")

    def test_workspace_header_precedes_the_build_and_is_not_repeated_in_the_results(self):
        run = check.run

        def observe(*args, **kwargs):
            self.assertIn(f"━━ Verrun check · {self.root.name} ━━", sys.stdout.getvalue())
            self.assertIn("\n  Workspace build · UNITTEST", sys.stdout.getvalue())
            self.assertTrue(sys.stdout.getvalue().endswith("\n\n"))
            return run(*args, **kwargs)

        with patch.object(check, "run", side_effect=observe):
            code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("Verrun check ·"), 1)
        self.assertNotIn("\x1b", output)

    def test_the_checks_pass_on_the_tree_and_no_task_or_evidence_of_one_is_made(self):
        before = self.git("status", "--short", "--ignored")
        code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        for part in ("no model call, no task, no RED or GREEN evidence", "4 files copied",
                     "UNITTEST  ✓ passed · exit 0 · ", "tests: 2 tests · 0 failed · 0 skipped · 1 report file",
                     "suites: test_calc", "Written outside build_directories: none",
                     "Source files changed by a check: none", "RED\n  not tried", "✓ Check passed · 2 tests"):
            self.assertIn(part, output)
        self.assertEqual([path for path in self.local() if not path.startswith("cache/baseline/")],
                         ["check/lock", "check/logs/UNITTEST-tests.digests.json",
                                        "check/logs/UNITTEST-tests/tests.xml",
                                        "check/logs/UNITTEST.stderr.log", "check/logs/UNITTEST.stdout.log",
                                        "check/readiness.json"],
                         "one folder of logs: no task folder, no state and no workspace left behind")
        cache = self.root / ".verrun/local/cache/baseline"
        saved, = cache.glob("*/metadata.json")
        destination = self.root.parent / "baseline-inventory"
        inventory = check.baseline_cache.restore(cache, saved.parent.name, destination)
        self.assertEqual(sum(sum(group.values()) for group in inventory.values()), 2)
        self.assertTrue((destination / "UNITTEST-tests/tests.xml").is_file())
        self.assertFalse((self.root / "build").exists(), "the checks ran in a copy, not in the working tree")
        self.assertEqual(self.git("status", "--short"), "", "the working tree is as it was")
        self.assertEqual((before, self.git("status", "--short", "--ignored")), ("", "!! .verrun/local/"),
                         "the only new thing is the ignored local folder")
        self.assertEqual(self.git("ls-files", "--", ".verrun/backlog"), "", "no task was registered")

    def test_a_second_run_replaces_the_logs_of_the_first(self):
        self.check()
        first = self.local()
        self.check()
        self.assertEqual(self.local(), first, "the logs do not grow with every run")

    def test_a_missing_runtime_or_failed_check_never_warms_the_cache(self):
        with patch.object(check.TreeQuality, "runtime_identity", return_value=[{"python": [None, None]}, {}]):
            self.assertEqual(self.check()[0], 0)
        self.assertFalse((self.root / ".verrun/local/cache/baseline").exists())
        self.add_check("BROKEN", "raise SystemExit(1)")
        self.assertEqual(self.check()[0], 1)
        self.assertFalse((self.root / ".verrun/local/cache/baseline").exists())

    def test_init_can_check_an_uncommitted_starter_without_inventing_a_baseline(self):
        self.git("checkout", "--orphan", "starter")
        output = StringIO()
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.initialize, "init", return_value=0), \
                patch.object(app.initialize, "continue_to_setup", return_value=True), \
                patch.object(app, "setup", return_value=0), patch("builtins.input", return_value="yes") as ask, \
                patch.object(app, "Providers", side_effect=AssertionError("unexpected model")), redirect_stdout(output):
            code = app.main(["init"], self.root)
        self.assertEqual(code, 0, output.getvalue())
        self.assertIn("check now?", ask.call_args.args[0])
        self.assertIn("✓ Check passed · 2 tests", output.getvalue())
        self.assertIn("first commit", output.getvalue())
        self.assertFalse((self.root / ".verrun/local/cache/baseline").exists())
        self.assertFalse((self.root / ".verrun/local/check/readiness.json").exists())
        self.assertEqual(self.git("symbolic-ref", "HEAD"), "refs/heads/starter")

    def test_json_is_one_document_and_the_lines_of_a_running_check_go_to_standard_error(self):
        code, output, errors = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["passed"], found["source_problem"], found["stopped"]), (0, True, None, None))
        unittest_check, = found["checks"]
        self.assertEqual((unittest_check["name"], unittest_check["ran"], unittest_check["passed"],
                          unittest_check["exit_code"]), ("UNITTEST", True, True, 0))
        group, = unittest_check["groups"]
        self.assertEqual((group["label"], group["pattern"], group["files"], group["tests"], group["failures"],
                          group["skipped"], group["suites"], group["problem"]),
                         ("tests", "build/tests.xml", ["tests.xml"], 2, 0, 0, ["test_calc"], None))
        self.assertEqual((found["changed_source_files"], found["written_outside_build_directories"]), ([], []))
        self.assertIn("not tried", found["red"])
        self.assertIn("[UNITTEST] Exit 0", errors)

    def test_the_tree_is_checked_as_it_stands_with_what_is_not_committed(self):
        path = self.root / "tests/test_calc.py"
        path.write_text(path.read_text().replace("    def test_double(self):", FAILING.lstrip("\n")
                                                 + "\n    def test_double(self):", 1))
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        for part in ("UNITTEST  ✗ FAILED · exit 1 · ", "tests: 3 tests · 1 failed · 0 skipped · 1 report file",
                     "failed: test_calc · ", "test_adds", "AssertionError", "✗ Check failed"):
            self.assertIn(part, output)


class NotPassingTest(Check):
    def test_failed_preparation_replaces_an_earlier_pass_even_when_no_check_started(self):
        self.assertEqual(self.check()[0], 0)
        stop = {"gate": "PREPARE", "passed": False, "environment_failure": True,
                "reason": "PREPARE could not prepare the working copy"}
        with patch.object(check.TreeQuality, "green", return_value=[stop]):
            code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["checks"], found["stopped"]), (1, [], stop["reason"]))
        self.assertFalse(json.loads((self.root / found["readiness"]).read_text())["passed"])

    def test_a_report_pattern_that_matches_no_file_is_said_in_plain_words(self):
        self.configure('reports = { tests = "build/tests.xml" }', 'reports = { tests = "build/junit/*.xml" }')
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("UNITTEST  ✗ FAILED · exit 0 · ", output)
        self.assertIn("tests: no report matched build/junit/*.xml", output)
        self.assertIn("✗ Check failed", output)

    def test_reports_that_ran_no_test_are_said_in_plain_words(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "T-tests").mkdir()
            (Path(folder) / "T-tests/tests.xml").write_text('<testsuite name="empty" tests="0" failures="0" errors="0"/>')
            found = check.group({"name": "T", "reports": {"tests": "build/tests.xml"}}, "tests",
                                dict(tests=0, failures=0, errors=0, skipped=0), Path(folder))
        self.assertEqual((found["problem"], found["suites"]), ("the reports ran no test", ["empty"]))
        item = {"name": "T", "ran": True, "passed": False, "exit_code": 0, "seconds": 1.0, "jdk": None,
                "could_not_fetch": False, "printed_expected_output": None, "groups": [found], "failures": []}
        self.assertIn("    tests: the reports ran no test (0 tests · 0 failed · 0 skipped · 1 report file)",
                      check.check_lines(item))

    def test_a_file_written_outside_the_build_folders_is_named(self):
        self.add_check("STRAY", "pathlib.Path('notes').mkdir(); pathlib.Path('notes/stray.txt').write_text('x')")
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("STRAY  ✓ passed · exit 0 · ", output)
        self.assertIn("Written outside build_directories: notes/stray.txt", output)
        self.assertIn("✗ Check failed", output)
        self.assertFalse((self.root / "notes").exists(), "it was written in the copy")

    def test_a_source_file_a_check_changed_is_named(self):
        self.add_check("FORMAT", "pathlib.Path('README.md').write_text('rewritten')")
        code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["passed"], found["changed_source_files"]), (1, False, ["README.md"]))
        self.assertNotEqual((self.root / "README.md").read_text(), "rewritten", "it was changed in the copy")

    def test_a_check_that_another_failed_before_is_shown_as_not_run(self):
        self.add_check("LATER", "pass")
        self.configure('"--discover", "tests"]', '"--discover", "no-such-folder"]')
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("UNITTEST  ✗ FAILED · exit ", output)
        self.assertIn("LATER  not run · UNITTEST failed first", output)

    def test_a_check_that_runs_only_for_changed_production_code_runs_here_too(self):
        self.add_check("CONSUMERS", "pass", more='when = "production"\n')
        code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        self.assertIn("CONSUMERS  ✓ passed · exit 0 · ", output)

    def test_files_of_a_check_that_ran_in_the_copy_of_another_checks_folder_are_named(self):
        # Review finding: a check after one that others need runs in a copy GREEN makes and removes. Its files
        # stopped the run there, and the report then showed no check and no file.
        self.add_check("USER", "pass", more='needs = "UNITTEST"\n')
        self.add_check("LATER", "pathlib.Path('notes').mkdir(); pathlib.Path('notes/stray.txt').write_text('x'); "
                                "pathlib.Path('README.md').write_text('rewritten')")
        code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["passed"]), (1, False))
        self.assertEqual(sorted((item["name"], item["passed"]) for item in found["checks"]),
                         [("LATER", True), ("UNITTEST", True), ("USER", True)], "every check that ran is shown")
        self.assertTrue(found["stopped"], "and the rule a GREEN holds that copy to is why the run stopped")
        self.assertEqual((found["written_outside_build_directories"], found["changed_source_files"]),
                         (["notes/stray.txt"], ["README.md"]))

    def test_a_report_that_cannot_be_read_stops_the_run_and_keeps_the_checks_before_it(self):
        self.add_check("BROKEN", "pass", report="<testsuite")
        code, output, _ = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("UNITTEST  ✓ passed · exit 0 · ", output)
        self.assertIn("stopped: BROKEN-extra: invalid JUnit XML evidence", output)
        self.assertIn("✗ Check failed", output)
        self.assertIn("check/logs/UNITTEST.stdout.log", self.local(), "the logs of what ran are kept")
        self.assertEqual([name for name in self.local() if "/run-" in name], [], "no copy is left behind")

    def test_a_check_that_does_not_finish_in_time_stops_the_run_with_a_report(self):
        from verrun.quality import run_process

        def run(argv, cwd, **options):
            # Only SLOW is supposed to time out. A busy host may need a second just to start Python.
            if options["label"] == "UNITTEST":
                self.assertEqual(options["timeout"], 1)
                options["timeout"] = 30
            return run_process(argv, cwd, **options)

        self.enterContext(patch("verrun.quality.run_process", run))
        self.configure("\n[quality]", "\n[verrun]\ntimeout_seconds = 1\n\n[quality]")
        self.add_check("SLOW", "import time; time.sleep(30)")
        code, output, _ = self.check("--json")
        found = json.loads(output)
        self.assertEqual((code, found["passed"]), (1, False))
        self.assertEqual([item["name"] for item in found["checks"]], ["UNITTEST"])
        self.assertIn("SLOW", found["stopped"])

    def test_a_second_run_at_the_same_time_is_refused_and_a_killed_runs_copy_is_removed(self):
        import fcntl
        home = self.root / ".verrun/local/check"
        (home / "run-left").mkdir(parents=True)
        (home / "run-left/tree.py").write_text("left by a run that was killed\n")
        with open(home / "lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.assertRaisesRegex(Blocked, "Another .* check is running in this repository"):
                self.check()  # the command line prints a refusal as [VERRUN] and exits 1
        self.assertTrue((home / "run-left").exists(), "a refused run removes nothing")
        code, output, _ = self.check()
        self.assertEqual(code, 0, output)
        self.assertFalse((home / "run-left").exists())

    def test_a_java_version_that_is_missing_and_not_required_is_counted_as_a_green_counts_it(self):
        missing = {"gate": "JAVA-11", "passed": True, "reason": "Java 11 unavailable", "missing": True}
        item = check.entry(missing, {"name": "JAVA-11"}, Path("."))
        self.assertEqual((item["ran"], item["passed"]), (False, True))
        self.assertEqual(check.check_lines(item), ["  JAVA-11  not run · Java 11 unavailable (not required: "
                                                   "require_all_java_versions is false)"])
        after = check.entry({"gate": "LATER", "passed": False, "reason": "TESTS failed first"}, {"name": "LATER"}, Path("."))
        self.assertEqual((after["passed"], check.check_lines(after)), (False, ["  LATER  not run · TESTS failed first"]))

    def test_a_source_file_inside_a_build_folder_is_said_first_and_no_check_runs(self):
        self.configure('build_directories = ["build", "__pycache__"]',
                       'build_directories = ["build", "__pycache__", "generated"]')
        extra = self.root / "src/generated/tables.py"
        extra.parent.mkdir()
        extra.write_text("x = 1\n")
        code, output, errors = self.check()
        self.assertEqual(code, 1, output)
        self.assertIn("NOT USABLE · A source file is inside a folder listed in build_directories: "
                      "src/generated/tables.py has generated in its path", output)
        self.assertIn("✗ Check failed · no check was run", output)
        self.assertNotIn("[UNITTEST]", output + errors)
        self.assertFalse((self.root / ".verrun/local").exists(), "nothing was copied or run")


class TreeChangesTest(unittest.TestCase):
    """The two rules a task's checks and verrun check share: what a command did to the copy it ran in."""

    def test_changed_deleted_and_stray_files_are_named_and_build_output_is_not(self):
        from verrun.core import read_manifest
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            for name in ("src/a.py", "src/b.py", "src/c.py"):
                (work / name).parent.mkdir(exist_ok=True)
                (work / name).write_text(name)
            names = {"src/a.py", "src/b.py", "src/c.py"}
            before = read_manifest(work, names)[1]
            self.assertEqual(check.tree_changes(work, names, before, ["build"]), ([], []))
            (work / "src/a.py").write_text("changed")
            (work / "src/b.py").unlink()
            (work / "build/deep").mkdir(parents=True)
            (work / "build/deep/out.txt").write_text("output")
            (work / "src/build").mkdir()
            (work / "src/build/out.txt").write_text("output at any depth")
            (work / "stray.txt").write_text("stray")
            (work / "link").symlink_to("src/c.py")
            self.assertEqual(check.tree_changes(work, names, before, ["build"]),
                             (["src/a.py", "src/b.py"], ["link", "stray.txt"]))


if __name__ == "__main__":
    unittest.main()
