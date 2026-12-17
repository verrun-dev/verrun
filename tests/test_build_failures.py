"""A build that fails without the task's change, and a build check run again without a model call.

The case behind it (F008): a broken local Maven cache stopped every WireMock test class while it loaded.
Surefire reported errors, not failures, and Verrun offered a model call to correct a candidate that
was right. Fake agents and gates throughout, except where Quality's own decisions are under test.
"""
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import test_verrun as legacy
import test_fast_flow as fast
from verrun import main as app
from verrun.providers import ProcessResult
from verrun.quality import Quality, expected_red, junit

CLASS_INIT_ERROR = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.example.shop.dsl.DslTest" tests="1" failures="0" errors="1" skipped="0">
  <testcase name="" classname="com.example.shop.dsl.DslTest" time="0.026">
    <error message="org/eclipse/jetty/util/thread/ThreadPool" type="java.lang.NoClassDefFoundError">trace</error>
  </testcase>
</testsuite>
"""
ERROR = {"suite": "pkg.Other", "test": "pkg.Other", "kind": "error", "type": "java.lang.NoClassDefFoundError",
         "message": "org/eclipse/jetty/util/thread/ThreadPool"}
HINT = "[WARNING] The POM for org.eclipse.jetty:jetty-server:jar:11.0.15 is invalid"
NOT_RUN = [{"gate": "MAVEN-JAVA-11", "passed": False, "reason": "MAVEN-JAVA-21 failed first"},
           {"gate": "CONSUMERS", "passed": False, "reason": "MAVEN-JAVA-21 did not pass"}]


def failed_build(source_passes):
    """The F008 build: errors in a class the task does not write, with the result of the same build without it."""
    record = {"gate": "MAVEN-JAVA-21", "passed": False, "exit_code": 1, "tests": 5, "failures": 0, "errors": 4,
              "hint": HINT, "failure_details": [dict(ERROR)]}
    record["baseline"] = ({"gate": "MAVEN-JAVA-21-BASELINE", "passed": True, "tests": 5} if source_passes else
                          {"gate": "MAVEN-JAVA-21-BASELINE", "passed": False, "exit_code": 1, "tests": 5,
                           "failures": 0, "errors": 4, "hint": HINT, "failure_details": [dict(ERROR)]})
    return [record, *(dict(item) for item in NOT_RUN)]


class SurefireTest(unittest.TestCase):
    def report(self, text):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder))
        (folder / "TEST-x.xml").write_text(text)
        return junit([folder / "TEST-x.xml"])

    def test_an_error_while_a_test_class_loads_is_collected_with_its_class_and_message(self):
        counts, failed = self.report(CLASS_INIT_ERROR)
        self.assertEqual(counts, {"tests": 1, "failures": 0, "errors": 1, "skipped": 0})
        self.assertEqual(failed, [{"suite": "com.example.shop.dsl.DslTest", "test": "com.example.shop.dsl.DslTest",
                                   "type": "java.lang.NoClassDefFoundError", "kind": "error",
                                   "message": "org/eclipse/jetty/util/thread/ThreadPool"}])

    def test_red_still_takes_only_assertion_failures(self):
        task = {"red_suite": "com.example.shop.dsl.DslTest", "red_marker": "[F001 regression]"}
        run = ProcessResult(["mvn"], 1, 1.0, "BUILD FAILURE\nThere are test failures", "")
        counts, failed = self.report(CLASS_INIT_ERROR)
        self.assertFalse(expected_red(run, counts, failed, task, legacy.RED))
        failed[0]["message"] += " [F001 regression]"  # not even with the marker in the message
        self.assertFalse(expected_red(run, {**counts, "errors": 0, "failures": 1}, failed, task, legacy.RED))


class BaselineDecisionTest(unittest.TestCase):
    """Quality.green builds the source without the change only when tests outside the task's own failed."""

    def green(self, failure):
        quality, built = Quality(legacy.CFG), []
        quality.check = lambda check, directory, evidence, runtime: {
            "gate": check["name"], "passed": False, "tests": 3, "failures": 1, "errors": 0, "failure_details": [failure]}
        quality.baseline = lambda check, before, evidence, runtime: built.append(check["name"]) or {"passed": False}
        task = {"test_files": [legacy.TEST_PATH], "production_changed": False}
        runtimes = {major: (Path("/jdk"), f"java {major}") for major in legacy.CFG["quality"]["java_versions"]}
        with tempfile.TemporaryDirectory() as temporary, patch("verrun.quality.java_runtimes",
                                                               return_value=runtimes):
            records = quality.green(task, Path(temporary), Path(temporary), Path(temporary) / "before", {})
        return records, built

    def test_a_failure_in_another_test_class_builds_the_source_without_the_change(self):
        records, built = self.green(dict(ERROR))
        self.assertEqual(built, ["MAVEN-JAVA-21"])
        self.assertEqual(records[0]["baseline"], {"passed": False})

    def test_a_failure_only_in_the_tasks_own_tests_builds_nothing_more(self):
        records, built = self.green({**ERROR, "suite": "pkg.T", "test": "redaction", "kind": "failure"})
        self.assertEqual(built, [])
        self.assertNotIn("baseline", records[0])


class SourceFailsTest(fast.FastFlow):
    def builds(self, *outcomes):
        """Each build returns the next outcome: a list of records, or True for the passing fake."""
        passing, queue, seen = self.gates.green, list(outcomes), []

        def green(task, workspace, evidence, before, edited):
            seen.append(len(self.providers.seen))
            outcome = queue.pop(0) if queue else True
            return passing(task, workspace, evidence, before, edited) if outcome is True else outcome
        self.gates.green = green
        return seen

    def test_a_build_that_fails_without_the_change_stops_without_a_model_call(self):
        self.registered()
        builds = self.builds(failed_build(source_passes=False))
        code, output = self.cli("run", "F001")
        state = self.state()
        self.assertEqual((code, state["stage"], state["resume_stage"]), (1, "BLOCKED", "GREEN_VERIFICATION"))
        self.assertEqual(self.stages(), ["tests", "implement"], "no correction was asked for or made")
        self.assertEqual((self.model_questions, state["corrections"]), ([], 0), "and the budget is untouched")
        self.assertNotIn("green_correction", state)
        self.assertIn("[CHECK] MAVEN-JAVA-21 · failed · 5 tests, 0 failures, 4 errors", output)
        self.assertIn("first failure: pkg.Other (error java.lang.NoClassDefFoundError): "
                      "org/eclipse/jetty/util/thread/ThreadPool", output)
        self.assertIn("MAVEN-JAVA-21 also fails without this task's changes", output)
        self.assertIn(f"The build said: {HINT}", output)
        self.assertIn("Evidence: .verrun/local/F001/green-evidence-", output)

        # The environment is fixed: a plain resume builds again, and the task goes on as approved.
        self.ok("resume", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["tests", "implement", "final-review"])
        self.assertEqual((builds, self.state()["corrections"]), ([2, 2], 0))

    def test_a_build_that_passes_without_the_change_is_corrected_as_before(self):
        self.registered()
        self.builds(failed_build(source_passes=True))
        self.ok("run", "F001")
        self.assertEqual(self.stages(), ["tests", "implement", "correct", "final-review"])
        (kind, question), = self.model_questions
        self.assertEqual(kind, "extra")
        self.assertIn("Failed test: pkg.Other (error java.lang.NoClassDefFoundError)",
                      self.flow().data["events"][-1]["note"] + question + str(self.providers.inputs[-2]))

    def test_recheck_builds_the_same_candidate_again_and_gives_the_correction_back(self):
        self.registered()
        builds = self.builds(failed_build(source_passes=True))
        self.models["extra"] = False  # the owner does not want the correction: the build was the problem
        code, _ = self.cli("run", "F001")
        state = self.state()
        self.assertEqual((code, state["stage"], state["resume_stage"], state["corrections"]),
                         (1, "PAUSED", "IMPLEMENTATION", 1))
        output = self.ok("resume", "F001", "--recheck")
        state = self.state()
        self.assertEqual(state["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["tests", "implement", "final-review"], "no correction call")
        self.assertEqual((builds, state["corrections"]), ([2, 2], 0))
        self.assertIn("Owner asked for the build checks again without a model call", output)
        self.assertEqual([kind for kind, _ in self.model_questions], ["extra"], "asked once, before the recheck")

    def test_recheck_is_refused_where_it_does_not_apply_and_changes_nothing(self):
        self.registered()
        before = self.task_files()
        code, _ = self.cli("resume", "F001", "--recheck")
        self.assertEqual((code, self.task_files()), (1, before))
        self.assertIn("--recheck only applies to a task that waits for a correction after failed build checks",
                      self.err.getvalue())

        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        self.models["extra"] = False  # a correction the final review asked for, not the build
        self.cli("run", "F001")
        self.assertEqual((self.state()["stage"], self.state()["resume_stage"]), ("PAUSED", "IMPLEMENTATION"))
        before = self.task_files()
        code, _ = self.cli("resume", "F001", "--recheck")
        self.assertEqual((code, self.task_files()), (1, before))


MARK = "[F037 regression]"
REBUILD = "building the same candidate again once, without a model call"
EMPTY = "The writer proposed no file changes"


class AutoRecheckTest(fast.FastFlow):
    """--auto builds the same candidate once more after an empty correction, and says so wherever it is read.

    The fake writer answers the nth correction with no file changes where n is in self.empties.
    """
    builds = SourceFailsTest.builds

    def setUp(self):
        super().setUp()
        self.empties, self.corrected = {1}, 0
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                self.corrected += 1
                if self.corrected in self.empties:
                    result.data["changes"] = []
            return result

        self.providers.invoke = invoke

    def auto(self, *argv):
        code, output = self.cli(*argv)
        return code, output + self.err.getvalue()

    def local(self, name):
        path = self.root / ".verrun/local/F001" / name
        return path.read_text() if path.is_file() else ""

    def reviews(self):
        return [prompt for prompt in self.providers.inputs if " · final-review · " in prompt.splitlines()[0]]

    def status(self):
        code, output = self.cli("status", "F001", "--json")
        self.assertEqual(code, 0, output)
        return json.loads(output)["tasks"][0]

    def test_auto_run_builds_the_same_candidate_again_and_completes(self):
        self.registered()
        builds = self.builds(failed_build(source_passes=True))
        code, text = self.auto("run", "F001", "--auto")
        state = self.state()
        self.assertEqual((code, state["stage"]), (0, "COMPLETED"), f"{MARK} the second build passed: {text}")
        self.assertEqual(self.stages(), ["tests", "implement", "correct", "final-review"],
                         f"{MARK} one correction call and no second one")
        self.assertEqual(len(builds), 2, f"{MARK} the same candidate was built once more")
        self.assertIn("proposed no file changes after failed build checks", text, f"{MARK} the terminal says why")
        self.assertIn(REBUILD, text, f"{MARK} the terminal says what happens")
        self.assertEqual((state.get("auto_recheck") or {}).get("outcome"), "passed", f"{MARK} the marker is saved")
        self.assertGreaterEqual(self.status()["model_calls"]["total"], len(self.stages()),
                                f"{MARK} the correction call stays counted")

    def test_the_note_reaches_the_final_review_the_report_and_status(self):
        self.registered()
        self.builds(failed_build(source_passes=True))
        self.auto("run", "F001", "--auto")
        state = self.state()
        prompts = self.reviews()
        self.assertEqual(len(prompts), 1, f"{MARK} the final review ran once, in the fast pipeline")
        prompt = prompts[0] if prompts else ""
        note = (state.get("auto_recheck") or {}).get("note", "")
        self.cli("report", "F001")
        report = self.local("REPORT.md").replace("\\", "")
        info = self.status()
        _, shown = self.cli("status", "F001")
        for where, found in (("the final review prompt", prompt), ("the saved note", note), ("REPORT.md", report),
                             ("status text", shown.replace("\\", "")),
                             ("status JSON", json.dumps(info.get("recheck")))):
            for fragment in ("MAVEN-JAVA-21", "pkg.Other", "passed when built again"):
                self.assertIn(fragment, found, f"{MARK} {fragment} is in {where}")
        self.assertIn("First build failed", note, f"{MARK} the note says the first build failed")

    def test_a_second_failure_stops_with_todays_message_and_no_second_rebuild(self):
        self.registered()
        self.empties = {1, 2}  # a replayed or a fresh answer after the stop is empty too
        builds = self.builds(failed_build(source_passes=True), failed_build(source_passes=True))
        code, text = self.auto("run", "F001", "--auto")
        state = self.state()
        self.assertEqual(code, app.STOPPED, text)
        self.assertIn(EMPTY, text, f"{MARK} the existing message")
        self.assertNotIn("Correction limit reached", text)
        self.assertEqual(len(builds), 2, f"{MARK} the same candidate was built once more, and not twice")
        self.assertEqual((state["stage"], state["resume_stage"]), ("BLOCKED", "IMPLEMENTATION"))
        self.assertEqual((state.get("auto_recheck") or {}).get("outcome"), "failed", f"{MARK} the rebuild failed")
        self.assertTrue(state.get("correction_reason") and state.get("green_correction"),
                        f"{MARK} the state is the one of today's stop")
        self.assertIn("[CHECK] MAVEN-JAVA-21 · failed", text, "the first failure stays visible")
        code, text = self.auto("resume", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, text)
        self.assertIn(EMPTY, text, f"{MARK} the message repeats")
        self.assertEqual(len(builds), 2, f"{MARK} no second automatic rebuild")

    def test_without_auto_an_empty_correction_still_stops(self):
        # Guards behavior that stays: this may pass before the change.
        self.registered()
        builds = self.builds(failed_build(source_passes=True))
        code, output = self.cli("run", "F001")
        text, state = output + self.err.getvalue(), self.state()
        self.assertEqual((code, state["stage"]), (1, "BLOCKED"), text)
        self.assertEqual(len(builds), 1, "exactly one build")
        self.assertIn(EMPTY, text)
        self.assertIn("--recheck", text)
        self.assertNotIn("building the same candidate again", text)
        self.assertNotIn("auto_recheck", state)

    def test_the_automatic_recheck_is_used_once_per_task_even_after_a_review_correction(self):
        self.registered()
        self.empties = {1, 3}  # the correction the review asks for (the second) has a change
        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        builds = self.builds(failed_build(source_passes=True), True, failed_build(source_passes=True))
        # A typed limit lets the run take the review's correction too; without one it stops there for a person.
        code, text = self.auto("run", "F001", "--auto", "--max-calls", "13")
        self.assertEqual(code, app.STOPPED, text)
        self.assertIn(EMPTY, text, f"{MARK} today's message")
        self.assertEqual(len(builds), 3, f"{MARK} one automatic rebuild in the task, no second one")
        self.assertEqual(self.stages().count("correct"), 3, f"{MARK} no further correction call")

    def test_a_failure_message_shaped_like_a_token_is_redacted_in_the_note(self):
        self.registered()
        records = failed_build(source_passes=True)
        records[0]["failure_details"][0]["message"] = "token " + legacy.FAKE_KEY
        self.builds(records)
        self.auto("run", "F001", "--auto")
        self.cli("report", "F001")
        shown = [line for line in self.local("REPORT.md").splitlines() if "built again" in line]
        note = json.dumps(self.state().get("auto_recheck"))
        prompts = self.reviews()
        self.assertTrue(shown and prompts and "pkg.Other" in note,
                        f"{MARK} the note is saved, in the prompt and in the report")
        for where, found in (("the saved note", note), ("the prompt", "".join(prompts)), ("REPORT.md", "".join(shown)),
                             ("status", json.dumps(self.status().get("recheck")))):
            for secret in (legacy.FAKE_KEY, legacy.FAKE_KEY[:12]):
                self.assertNotIn(secret, found, f"{MARK} no token or prefix of one in {where}")

    def test_a_token_broken_over_two_lines_is_redacted_in_the_note(self):
        self.registered()
        records = failed_build(source_passes=True)
        records[0]["failure_details"][0]["message"] = "token " + legacy.FAKE_KEY[:14] + "\n" + legacy.FAKE_KEY[14:]
        self.builds(records)
        self.auto("run", "F001", "--auto")
        self.cli("report", "F001")
        note = json.dumps(self.state().get("auto_recheck"))
        self.assertIn("pkg.Other", note, f"{MARK} the note is saved")
        for where, found in (("the saved note", note), ("the prompt", "".join(self.reviews())),
                             ("REPORT.md", "".join(line for line in self.local("REPORT.md").splitlines()
                                                   if "built again" in line)),
                             ("status", json.dumps(self.status().get("recheck")))):
            for part in (legacy.FAKE_KEY[:14], legacy.FAKE_KEY[14:]):
                self.assertNotIn(part, found, f"{MARK} no half of a token broken over two lines in {where}")

    def test_a_control_character_in_the_failure_message_does_not_reach_the_note(self):
        self.registered()
        records = failed_build(source_passes=True)
        records[0]["failure_details"][0]["message"] = "boom\x1b[2Jgone\x07"
        self.builds(records)
        self.auto("run", "F001", "--auto")
        note = (self.state().get("auto_recheck") or {}).get("note", "")
        self.assertIn("pkg.Other", note, f"{MARK} the note is saved")
        self.assertTrue(note.isprintable(), f"{MARK} nothing a terminal would act on is in the note: {note!r}")

    def test_the_correction_call_is_not_handed_back_to_the_approved_calls(self):
        self.registered()
        self.builds(failed_build(source_passes=True))
        self.auto("run", "F001", "--auto")
        allowance = self.state()["model_calls"]
        self.assertEqual((allowance["started"].get("correct"), allowance["extra"]), (1, 1),
                         f"{MARK} the correction call that was made stays counted against the approved calls")

    def test_a_failure_in_the_tasks_own_tests_is_never_rebuilt_automatically(self):
        # Guards behavior that stays: an empty answer to a failure in the task's own tests goes to the test writer.
        from verrun.workflow import Workflow
        waiting = {"green_correction": {"candidate": "c"}}
        flow = types.SimpleNamespace(auto=True, data=dict(waiting), recheck_refusal=lambda: None)
        self.assertTrue(Workflow.auto_recheck_due(flow), "a failure outside the task's tests is rebuilt once")
        flow.data["test_failures"] = [{"test": "T.redaction"}]
        self.assertFalse(Workflow.auto_recheck_due(flow),
                         f"{MARK} a failure in the task's own tests is for the test writer, not for a rebuild")

    def test_a_state_without_a_note_or_with_a_stale_one_shows_no_recheck(self):
        # Guards behavior that stays: the first part may pass before the change.
        self.registered()
        self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        stale = {"candidate": "0" * 64, "gate": "MAVEN-JAVA-21", "first_failure": "pkg.Other", "outcome": "passed",
                 "note": "First build failed: STALE-NOTE; the unchanged candidate passed when built again."}
        for name, change in (("without the key", None), ("with a note for another candidate", stale)):
            with self.subTest(name):
                path = self.root / ".verrun/local/F001/state.json"
                data = json.loads(path.read_text())
                data.pop("auto_recheck", None)
                if change:
                    data["auto_recheck"] = change
                path.write_text(json.dumps(data, indent=2))
                self.assertNotIn("recheck", self.status(), f"{MARK} status JSON has no recheck key")
                _, shown = self.cli("status", "F001")
                self.assertNotRegex(shown, r"(?m)^\s*Recheck\b", f"{MARK} no Recheck row")
                self.cli("report", "F001")
                self.assertNotIn("STALE-NOTE", self.local("REPORT.md"), f"{MARK} no stale note in REPORT.md")
                self.assertNotIn("built again", self.local("REPORT.md"), f"{MARK} no note line in REPORT.md")


if __name__ == "__main__":
    unittest.main()
