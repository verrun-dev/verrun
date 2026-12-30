"""A new test that RED accepted does not pass in GREEN: it is missing there, or it still fails.

A missing test is told apart from a skipped one and one that ran elsewhere. For a test that still fails while the
developer changes nothing and names it, the builds cannot tell a wrong test from a wrong product. No writer gets the
test then: the owner gets one diagnosis and one command. The rules are checked on plain values, the rest with the real
CLI, fake agents and fake build checks.
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run as autorun
import test_verrun as legacy
from verrun import main as app
from verrun.quality import identity_text
from verrun.task_views import stop_decisions
from verrun.workflow_steps import red_in_green

JVM = {"module": "shop", "suite": "com.example.OrderTest", "class": "com.example.OrderTest",
       "name": "refusesAnEmptyOrder"}
PYTHON = {"module": "", "suite": "tests/test_orders.py", "class": "OrdersTest",
          "name": "test_an_empty_order_is_refused"}
JVM_FAILED = {"module": "shop", "suite": "com.example.OrderTest", "test": "refusesAnEmptyOrder", "kind": "failure",
              "type": "org.opentest4j.AssertionFailedError", "message": "expected: <0> but was: <1>"}
PYTHON_FAILED = {"suite": "test_orders", "test": "OrdersTest.test_an_empty_order_is_refused", "kind": "failure",
                 "type": "AssertionError", "message": "1 != 0"}


def check(*failures, gate="MAVEN-JAVA-21", **facts):
    return {"gate": gate, "passed": False, "exit_code": 1, "tests": 4, "failures": len(failures), "errors": 0,
            "failure_details": list(failures), **facts}


class RedFailures(unittest.TestCase):
    """Which failed checks leave nothing but accepted RED tests to explain."""

    def test_control_spaces_inside_a_key_or_after_bearer_hide_the_entire_value(self):
        first, last = "Zq7" * 4, "Xw9" * 5
        for space in "\v\f\x1c\x1d\x1e\x1f":
            for form, value in (("inside", "sk-" + first + space + last), ("between", "Bearer" + space + first + last)):
                with self.subTest(code=ord(space), form=form):
                    text = red_in_green.failure_line({**JVM_FAILED, "message": value})
                    self.assertTrue("[redacted]" in text and first not in text and last not in text)
        self.assertTrue(red_in_green.failure_line({**JVM_FAILED, "message": "1\f2\n3\t4"}).endswith("1 2 3 4"))

    def test_a_failure_is_matched_to_its_accepted_test_in_both_report_shapes(self):
        for accepted, failed in ((JVM, JVM_FAILED), (PYTHON, PYTHON_FAILED)):
            with self.subTest(failed=failed["test"]):
                self.assertEqual(red_in_green.red_failures([{"gate": "DIFF-1", "passed": True}, check(failed)],
                                                            [accepted]), [failed])

    def test_the_same_failure_on_two_runtimes_counts_once(self):
        records = [check(JVM_FAILED), check(JVM_FAILED, gate="MAVEN-JAVA-11"),
                   {"gate": "CONSUMERS", "passed": False, "reason": "MAVEN-JAVA-21 did not pass"}]
        self.assertEqual(red_in_green.red_failures(records, [JVM]), [JVM_FAILED])

    def test_any_other_failure_is_the_developers_to_correct(self):
        other = {**JVM_FAILED, "test": "keepsOtherOrders"}
        for name, records in (
                ("another test failed too", [check(JVM_FAILED, other)]),
                ("the same name in another module", [check({**JVM_FAILED, "module": "billing"})]),
                ("the same name in another class", [check({**JVM_FAILED, "suite": "com.example.OtherTest"})]),
                ("more failed than the record names", [check(JVM_FAILED, failures=11)]),
                ("a check that failed without a failed test", [check(JVM_FAILED), check(gate="LINT")]),
                ("nothing failed", [{"gate": "MAVEN-JAVA-21", "passed": True}])):
            with self.subTest(name):
                self.assertEqual(red_in_green.red_failures(records, [JVM]), [])
        self.assertEqual(red_in_green.red_failures([check(JVM_FAILED)], []), [], "RED accepted nothing")


class MissingInGreen(unittest.TestCase):
    def test_each_missing_test_is_told_with_what_the_reports_have(self):
        name, others = identity_text(JVM), [({**JVM, "name": "keepsOrders"}, "passed")]
        for ran, why in ((others + [(JVM, "skipped")], "skipped"),
                         (others + [({**JVM, "module": "billing"}, "passed")],
                          "ran only as billing com.example.OrderTest.refusesAnEmptyOrder"),
                         (others, "in no test report"), ([], "in no test report")):
            with self.subTest(why):
                self.assertEqual(red_in_green.missing([name], [JVM], ran), [f"{name} ({why})"])

    def test_nothing_is_said_when_the_reports_are_not_known(self):
        self.assertEqual(red_in_green.missing([identity_text(JVM)], [JVM], None), [identity_text(JVM)])


class NamedInTheReport(unittest.TestCase):
    def named(self, report, failure):
        return bool(red_in_green.named(report, [failure]))

    def test_a_report_names_a_test_with_or_without_its_class(self):
        for failure, report in (
                (PYTHON_FAILED, "`OrdersTest.test_an_empty_order_is_refused` counts orders from another test."),
                (PYTHON_FAILED, "tests/test_orders.py::OrdersTest::test_an_empty_order_is_refused is wrong"),
                (JVM_FAILED, "OrderTest.refusesAnEmptyOrder() expects the old text"),
                ({**JVM_FAILED, "test": "refusesAnEmptyOrder$shop"}, "refusesAnEmptyOrder is wrong"),
                ({**JVM_FAILED, "test": "refuses an empty order"}, "The test `refuses an empty order` is wrong"),
                ({**JVM_FAILED, "test": "refuses"}, "OrderTest: refuses is wrong")):
            with self.subTest(report=report):
                self.assertTrue(self.named(report, failure))

    def test_ordinary_words_and_other_tests_name_nothing(self):
        for failure, report in (
                (PYTHON_FAILED, "Nothing to change."), (PYTHON_FAILED, "test_an_empty_order_is_refused_twice is wrong"),
                (JVM_FAILED, "refusesAnEmptyOrderTwice is wrong"),
                ({**JVM_FAILED, "test": "refuses"}, "The service refuses the order, as the specification says.")):
            with self.subTest(report=report):
                self.assertFalse(self.named(report, failure))


RED = {"module": "", "suite": "pkg.T", "class": "pkg.T", "name": "redactsEveryKey"}
FAILED = {"suite": "pkg.T", "test": "redactsEveryKey", "kind": "failure", "type": "org.opentest4j.AssertionFailedError",
          "message": "expected: <a>\nbut was: <b>"}
BLAMES = "No production change. The new test `redactsEveryKey` compares two separate instances, so it cannot hold.\n"


FOCUSED = {"gate": "TARGETED-GREEN", "targeted_evidence": "targeted-green", "red_passed": 0}


class DisputedTest(autorun.AutoRun):
    def setUp(self):
        super().setUp()
        self.report, self.changes, self.failing, self.facts = BLAMES, [], [FAILED], {}
        red, green, invoke = self.gates.red, self.gates.green, self.providers.invoke

        def accepted(*args):
            return [{**record, "red_tests": [dict(RED)]} for record in red(*args)]

        def checked(task, workspace, evidence, before, edited):
            records = green(task, workspace, evidence, before, edited)
            unchanged = (workspace / legacy.PROD_PATH).read_text() == "implemented\n"
            return [check(*self.failing, **self.facts)] if unchanged else records

        def answered(role, model, prompt, cwd, schema):
            result = invoke(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                result.data.update(report=self.report, changes=[dict(change) for change in self.changes])
            return result

        self.gates.red, self.gates.green, self.providers.invoke = accepted, checked, answered
        self.gates.green_queue = [True] * 9

    def status(self):
        return json.loads(self.ok("status", "F001", "--json"))["tasks"][0]

    def diagnosed(self, code, output, *, calls):
        info, data = self.status(), self.state()
        self.assertNotEqual(code, 0, output)
        self.assertEqual((data["stage"], data["resume_stage"], info["stop_code"]),
                         ("BLOCKED", "IMPLEMENTATION", "test_disputed"), output)
        self.assertEqual(self.stages(), calls)
        for said in ("redactsEveryKey", "expected: <a> but was: <b>", "/report.md", "cannot tell"):
            self.assertIn(said, info["stopped"])
        self.assertEqual(info["next"]["commands"], ["./verrun worktree F001"], "one way on, whoever is wrong")
        self.assertNotIn("final", data["approvals"])
        self.assertEqual(data["edits"][legacy.PROD_PATH], "implemented\n", "the candidate is kept as it was")

    def earlier_stop(self, code, output):
        info = self.status()
        self.assertEqual((code, info["stop_code"]), (app.STOPPED, "blocked"), output)
        self.assertTrue(info["stopped"].startswith("The writer proposed no file changes;"), info["stopped"])
        self.assertIn("./verrun resume F001 --retry-agent", info["next"]["commands"])
        self.assertNotIn("./verrun worktree F001", info["next"]["commands"])

    def test_an_automatic_run_builds_once_more_and_asks_no_writer_again(self):
        code, output = self.auto(*autorun.NEW)
        self.diagnosed(code, output, calls=["refine", "tests", "implement", "correct"])
        self.assertEqual(self.gates.calls, ["red", "green", "green"], "one more build of it, without a call")
        self.assertFalse(self.committed())

    def test_a_resume_repeats_the_diagnosis_without_a_call(self):
        self.auto(*autorun.NEW)
        before = self.stages()
        for flags in ((), ("--auto",)):
            with self.subTest(flags=flags):
                code, output = self.auto("resume", "F001", *flags)
                self.diagnosed(code, output, calls=before)

    def test_a_manual_run_gets_the_same_diagnosis(self):
        self.terminal, self.models["more"] = True, True
        code, output = self.cli("new", "bug", "Keep path encoding stable")
        self.diagnosed(code, output + self.err.getvalue(), calls=["refine", "tests", "implement", "correct"])
        self.assertEqual(self.gates.calls, ["red", "green"])

    def test_a_red_test_that_green_skips_is_no_dispute_and_calls_no_writer(self):
        name, self.gates.ran = identity_text(RED), {"MAVEN-JAVA-21": [(dict(RED), "skipped")]}
        self.gates.green = lambda *args: [
            {"gate": "MAVEN-JAVA-21", "passed": False, "exit_code": 0, "tests": 4, "skipped": 1},
            {"gate": "RED-IN-GREEN", "passed": False, "expected": 1, "absent": [name]}]
        code, output = self.auto(*autorun.NEW)
        info = self.status()
        self.assertEqual((code, info["stop_code"], self.stages()),
                         (app.STOPPED, "missing_evidence", ["refine", "tests", "implement"]), output)
        self.assertIn(f"Missing: {name} (skipped).", info["stopped"])
        self.assertIn("./verrun worktree F001 shows the candidate", info["stopped"])
        self.assertIn("./verrun resume F001", info["next"]["commands"])
        self.assertNotIn("final", self.state()["approvals"])

    def test_the_owner_can_still_ask_the_developer_again_and_a_production_change_goes_on(self):
        self.auto(*autorun.NEW)
        self.changes = [{"path": legacy.PROD_PATH, "before": "implemented\n", "after": "corrected\n"}]
        self.providers.retry_agent = True  # the fixture hands out its own providers, so the option is set on them
        code, output = self.auto("resume", "F001", "--retry-agent", "--auto")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages()[4:], ["correct", "final-review"])

    def test_a_report_that_names_no_failed_test_keeps_the_earlier_stop_and_its_one_retry(self):
        self.report = "I found nothing to change.\n"
        code, output = self.auto(*autorun.NEW)
        self.earlier_stop(code, output)

    def test_after_a_failed_focused_run_no_second_answer_is_bought(self):
        self.facts = FOCUSED
        self.diagnosed(*self.auto(*autorun.NEW), calls=["refine", "tests", "implement", "correct"])

    def test_after_a_failed_focused_run_a_report_that_names_no_test_still_gets_its_one_retry(self):
        self.facts, self.report = FOCUSED, "I found nothing to change.\n"
        self.auto(*autorun.NEW)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "correct", "correct"])

    def test_another_failed_test_is_still_the_developers(self):
        self.failing = [FAILED, {**FAILED, "suite": "pkg.Existing", "test": "keepsThePath"}]
        self.earlier_stop(*self.auto(*autorun.NEW))


class OwnerDecides(unittest.TestCase):
    def test_no_automatic_continuation_answers_for_the_owner(self):
        stop = stop_decisions.Stop("BLOCKED", "IMPLEMENTATION", "GREEN fails on a test", "F001",
                                   event_code=red_in_green.CODE)
        decision = stop_decisions.continuation_decision(stop, calls_remaining_in_allowance=9,
                                                        preapproved_extra_calls=9, calls_needed=1)
        self.assertEqual((decision.category, decision.action), ("owner_required", None))
        self.assertEqual(stop_decisions.stop_code(stop), red_in_green.CODE)


if __name__ == "__main__":
    unittest.main()
