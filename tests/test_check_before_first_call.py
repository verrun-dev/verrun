"""Before its first model call a task finds out whether the project's own checks pass on the source.

The real CLI runs with fake agents that count their calls. verrun check itself is replaced by a fake that counts its
runs and answers as a project would: no build tool is started. What is proved: a failing source stops a new task
with no model call and leaves it registered and unrefined, which record is trusted and which is not, what --no-check
and --check do, and the note about changes that are not committed.
"""
import argparse
import unittest
from unittest.mock import patch

import test_auto_run as autorun
from verrun import main as app, precheck, readiness
from verrun.cli import cli

NEW = ("new", "bug", "Keep path encoding stable")
BLOCKED = "[VERRUN] BLOCKED · The project's checks fail before this change. No model was called."
EMPTY = "no report matched shop/target/surefire-reports/TEST-*.xml"


def group(problem):
    return {"label": "shop", "pattern": "x", "files": [], "tests": 0, "failures": 0, "errors": 0, "skipped": 0,
            "suites": [], "problem": problem}


def found(passed=True, problem=None, command=("mvn", "verify")):
    item = {"name": "MAVEN", "ran": True, "passed": passed, "exit_code": 0 if passed else 1, "seconds": 1.0,
            "jdk": None, "could_not_fetch": False, "printed_expected_output": None, "failures": [],
            "groups": [group(problem)] if problem else [], "command": list(command)}
    return {"root": "", "source_files": 1, "source_problem": None, "checks": [item], "changed_source_files": [],
            "written_outside_build_directories": [], "stopped": None, "red": "", "logs": None, "seconds": 13.2,
            "passed": passed, "readiness": None}


class Gate(autorun.AutoRun):
    def setUp(self):
        super().setUp()
        self.runs = []
        self.stored = ("none", "no record has been written")
        # What this machine lacks is no part of these tests: no JDK is looked for and no PATH is read.
        self.enterContext(patch("verrun.precheck.setup_problems", return_value=[]))

    def fake_run(self, outcome):
        def run(*args, **kwargs):
            self.runs.append(1)
            return outcome
        return run

    def invoked(self, outcome, *argv, auto=True):
        with patch("verrun.precheck.check.run", side_effect=self.fake_run(outcome)), \
                patch("verrun.precheck.readiness.read", return_value=self.stored):
            return (self.auto if auto else self.cli)(*argv)

    def new_task(self, outcome, *flags):
        return self.invoked(outcome, *NEW, "--auto", *flags)

    def refined(self):
        return "refinement" in self.state()


class FailingSourceTest(Gate):
    def test_checks_that_fail_stop_a_new_task_with_no_model_call_and_leave_it_unrefined(self):
        code, output = self.new_task(found(False), "--check")
        self.assertEqual((code, self.stages(), self.runs), (app.STOPPED, [], [1]), output)
        self.assertEqual((self.state()["stage"], self.refined()), ("BACKLOG", False), "registered, not refined")
        self.assertIn("MAVEN  FAILED · exit 1", output)
        self.assertIn(BLOCKED, output)
        self.assertIn(f"To work on the failure itself: {cli()} refine F001 --no-check", output)
        self.assertEqual((self.questions, self.model_questions), ([], []), "nobody was asked and no call was shown")

    def test_a_failing_command_points_to_check_and_an_empty_report_group_to_review_checks(self):
        _, output = self.new_task(found(False), "--check")
        self.assertIn(f"Next: {cli()} check", output)
        self.assertNotIn("--review-checks", output)
        self.tearDown(), self.setUp()
        _, output = self.new_task(found(False, EMPTY), "--check")
        self.assertIn(f"Next: {cli()} init --review-checks", output)
        self.assertIn(f"shop: {EMPTY}", output)
        self.tearDown(), self.setUp()
        _, output = self.new_task(found(False, "the reports ran no test"), "--check")
        self.assertIn(f"Next: {cli()} init --review-checks", output)

    def test_a_direct_refine_checks_and_stops_with_exit_1(self):
        self.ok(*NEW)
        code, output = self.invoked(found(False), "refine", "F001", "--check", auto=False)
        self.assertEqual((code, self.stages(), self.runs, self.state()["stage"]), (1, [], [1], "BACKLOG"), output)
        self.assertIn(BLOCKED, output)

    def test_without_check_a_task_is_not_checked_at_all(self):
        code, output = self.new_task(found(False))
        self.assertEqual((code, self.runs, self.state()["stage"]), (0, [], "COMPLETED"), output)
        self.assertNotIn("[CHECK] Project checks", output)


class PassingSourceTest(Gate):
    def test_a_passing_source_goes_on_and_calls_the_refiner_once(self):
        code, output = self.new_task(found(True), "--check")
        self.assertEqual((code, self.runs, self.stages().count("refine")), (0, [1], 1), output)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        line = "[CHECK] Project checks pass on the source · 13 s · no model was called yet"
        self.assertIn(line, output)
        self.assertLess(output.index(line), output.index("[MODEL] F001 · refine · refiner"))

    def test_a_second_refine_of_the_same_task_does_not_check_again(self):
        self.ok(*NEW)
        self.invoked(found(True), "refine", "F001", "--check", auto=False)
        self.assertEqual((self.runs, self.refined()), ([1], True))
        self.invoked(found(True), "refine", "F001", "--check", auto=False)
        self.assertEqual(self.runs, [1], "a task that has a refinement is not checked again")


class WhichRecordIsTrustedTest(Gate):
    def runs_with(self, record):
        self.stored = record
        code, output = self.new_task(found(True), "--check")
        self.assertEqual(code, 0, output)
        return output

    def test_a_current_record_that_passed_means_no_run_and_no_line(self):
        output = self.runs_with(("current", {"passed": True}))
        self.assertEqual(self.runs, [])
        self.assertNotIn("[CHECK] Project checks", output)

    def test_a_record_that_passed_and_is_stale_only_because_the_source_changed_means_a_run(self):
        self.runs_with(("stale", {"passed": True}, [readiness.SOURCE_REASON]))
        self.assertEqual(self.runs, [1])

    def test_a_record_of_another_setup_means_a_run(self):
        self.runs_with(("stale", {"passed": True}, [readiness.SETUP_REASON]))
        self.assertEqual(self.runs, [1])

    def test_a_stale_record_for_both_reasons_means_a_run(self):
        self.runs_with(("stale", {"passed": True}, [readiness.SETUP_REASON, readiness.SOURCE_REASON]))
        self.assertEqual(self.runs, [1])

    def test_a_failed_record_is_never_trusted_current_or_stale(self):
        self.runs_with(("current", {"passed": False}))
        self.assertEqual(self.runs, [1])
        self.tearDown(), self.setUp()
        self.runs_with(("stale", {"passed": False}, [readiness.SOURCE_REASON]))
        self.assertEqual(self.runs, [1])

    def test_no_record_means_a_run(self):
        self.runs_with(("none", "no record has been written"))
        self.assertEqual(self.runs, [1])


class NoCheckTest(Gate):
    def test_no_check_calls_the_refiner_although_the_checks_fail_and_says_so(self):
        code, output = self.new_task(found(False), "--no-check")
        self.assertEqual((code, self.runs, self.stages().count("refine")), (0, [], 1), output)
        self.assertIn("[CHECK] Skipped: --no-check", output)

    def test_it_is_remembered_for_the_task_so_a_later_command_does_not_check(self):
        self.new_task(found(False), "--no-check")
        self.assertIs(self.state().get("no_check"), True)
        flow = self.flow()
        with patch("verrun.precheck.check.run", side_effect=self.fake_run(found(False))):
            self.assertTrue(app.before_first_call(flow, self.root, flow.cfg, self.root / ".verrun/local",
                                                  argparse.Namespace(check=True, no_check=False)))
        self.assertEqual(self.runs, [])

    def test_check_and_no_check_together_skip_the_check(self):
        code, output = self.new_task(found(False), "--check", "--no-check")
        self.assertEqual((code, self.runs), (0, []), output)


class WhenTheCheckIsNotWantedTest(Gate):
    def test_a_repository_without_checks_and_a_documentation_task_never_run_the_check(self):
        cfg = {"quality": {"checks": []}}
        self.assertFalse(precheck.wanted(cfg, {"kind": "bug"}))
        cfg = {"quality": {"checks": [{"name": "MAVEN"}]}}
        self.assertTrue(precheck.wanted(cfg, {"kind": "bug"}))
        self.assertFalse(precheck.wanted(cfg, {"kind": "docs"}))

    def test_a_documentation_task_is_not_checked(self):
        code, output = self.invoked(found(False), "new", "docs", "Explain the paths", "--auto", "--check")
        self.assertEqual(self.runs, [], output)

    def test_without_the_flag_nothing_runs_even_at_a_terminal(self):
        self.terminal = True
        self.new_task(found(False))
        self.assertEqual(self.runs, [])


class UncommittedNoteTest(Gate):
    def note(self):
        self.ok(*NEW)
        code, output = self.invoked(found(True), "refine", "F001", auto=False)
        return [line for line in output.splitlines() if line.startswith("Note: ")]

    def test_one_changed_tracked_source_file_is_noted_and_nothing_stops(self):
        path = self.root / app.__dict__.get("PROD", "") if False else self.root / autorun.legacy.PROD_PATH
        path.write_text(path.read_text() + "\n// edited\n")
        notes = self.note()
        self.assertEqual(notes, [f"Note: 1 source files differ from the last commit (first: {autorun.legacy.PROD_PATH}). "
                                 "The task builds on them, and verrun commit will ask you about them."])
        self.assertTrue(self.refined(), "the task went on")

    def test_a_clean_tree_has_no_note(self):
        self.assertEqual(self.note(), [])


if __name__ == "__main__":
    unittest.main()
