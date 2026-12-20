"""F069: a final review that asks for test changes and also has blocking findings about code or documentation is
corrected in one round: the test writer first, then the implementation writer, then one GREEN and one final review.

The workflow runs with the fake agents and gates of test_resilience (test_intake's fake stages): no model, network or
provider CLI is used. No value here is credential-shaped.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as legacy
from test_resilience import Fixture
from verrun import views
from verrun.core import Blocked
from verrun.workflow import LimitReached

MARK = "[F069 regression]"
KEY = "pending_implementation"
REPORT = "## Required change\nSynthetic reviewer report MIXED-SENTINEL.\n"
EMPTY = "No production change is needed: the empty case is already handled by the existing branch.\n"
TEST_CORRECTION = "final review requires test changes"
TEST_ONLY = f"{legacy.TEST_PATH}:12 asserts nothing"
PRODUCTION = f"{legacy.PROD_PATH} misses the empty case"
BARE_TEST = "T.kt lacks a case for an empty path"
NO_FILE = "The error message is unclear"
MIXED = "T.kt:4 and P.kt disagree on the empty path"
LOOKALIKES = "T.kt asserts nothing; OldP.kt and P.kt.bak are not files of this task"
ROUND = ["tests", "correct", "final-review"]


def blocking(text):
    return {"text": text, "severity": "blocking"}


def mixed(*findings):
    """A final review that asks for test changes with these blocking findings, then one that approves."""
    return [("CHANGES_REQUIRED", True, list(findings)), ("APPROVED", False, None)]


class MixedFixture(Fixture):
    """Final reviews follow a script per role: (verdict, test changes required, blocking finding texts or None)."""

    def setUp(self):
        super().setUp()
        self.final, self.empty_answer = {}, False
        self.key_before_test_writer, self.at_correct, self.asks = [], [], []
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            if stage == "final-review" and self.final.get(role):
                verdict, required, findings = self.final[role].pop(0)
                data["verdict"] = verdict
                if verdict != "APPROVED":
                    data["report"] = REPORT
                if "test_changes_required" in data:
                    data["test_changes_required"] = required
                if findings is not None:
                    new = list(findings)
                    for item in data.get("previous_findings", []):
                        for text in new:
                            if f"- {item['id']} · {text}" in prompt:
                                item.update(status="unresolved", evidence="The previous mismatch remains.")
                                new.remove(text)
                                break
                    late = {"origin": "introduced"} if "previous_findings" in data else {}
                    data["findings"] = [{**blocking(text), **late} for text in new]
            elif stage == "tests" and TEST_CORRECTION in prompt:
                self.key_before_test_writer.append(KEY in self.saved())
                change = data["changes"][0]
                change["after"] = change["after"].replace("redaction()", f"alias{self.providers.count('tests')}()")
            elif stage == "correct":
                self.at_correct.append({"gates": list(self.gates.calls),
                                        "production": (cwd / legacy.PROD_PATH).read_text()})
                if self.empty_answer:
                    data.update(report=EMPTY, changes=[])
                else:
                    number = self.providers.count("correct")
                    data.update(report="Corrected the implementation.\n", changes=[
                        {"path": legacy.PROD_PATH, "before": (cwd / legacy.PROD_PATH).read_text(),
                         "after": f"implemented and corrected {number}\n"}])
            return result

        self.providers.invoke = invoke

    def saved(self):
        return json.loads((self.root / ".verrun/local/F001/state.json").read_text())

    def start(self, code=(), security=(), *, green=True, risk=None):
        if green:
            self.providers.detail.update(verification="green", red_suite=None)
        if risk:
            self.providers.detail.update(risk=risk)
        self.final = {"code_reviewer": list(code), "security_reviewer": list(security)}
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def drive(self, flow, stop=None):
        """Everything the step printed, and the Blocked it stopped with or None."""
        output = StringIO()
        try:
            with redirect_stdout(output):
                flow.advance(stop=stop)
        except Blocked as error:
            return output.getvalue(), error
        return output.getvalue(), None

    def waiting(self, flow):
        """Run to the first final review, then to the test writer step that review leads to."""
        for stop in ("FINAL_REVIEW", "TEST_IMPLEMENTATION"):
            _, error = self.drive(flow, stop)
            self.assertIsNone(error, f"{MARK} fixture: the run reaches {stop}: {error}")
        self.assertEqual(flow.data["stage"], "TEST_IMPLEMENTATION", f"{MARK} fixture: the tests go back first")
        return flow

    def stages(self):
        return [stage for stage, _, _ in self.providers.seen]

    def after_first_review(self):
        stages = self.stages()
        start = stages.index("final-review") if "final-review" in stages else len(stages)
        return stages[start + 1:]

    def prompts(self, stage):
        return [prompt for prompt in self.providers.inputs if f" · {stage} · " in prompt.splitlines()[0]]

    def moves(self, flow):
        return [(event["from"], event["to"]) for event in flow.data["events"]]

    def counters(self, flow):
        return flow.data["corrections"], flow.data.get("review_corrections", 0)

    def finished(self, flow, error):
        self.assertIsNone(error, f"{MARK} the run is not stopped: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")


class TestRouteTest(MixedFixture):
    def test_a_production_finding_runs_the_implementation_writer_after_the_test_writer(self):
        flow = self.start(mixed(TEST_ONLY, PRODUCTION))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND,
                         f"{MARK} the test writer, then the implementation writer, then one final review")
        self.assertEqual(self.gates.calls.count("green"), 2, f"{MARK} exactly one GREEN between the two reviews")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one correction in each counter")
        correct = self.prompts("correct")
        self.assertEqual(len(correct), 1, f"{MARK} the implementation writer is called once")
        self.assertIn(PRODUCTION, correct[0], f"{MARK} the implementation writer gets the production finding")
        self.assertNotIn(TEST_ONLY, correct[0], f"{MARK} a finding about tests alone is not its work")
        self.assertIn("MIXED-SENTINEL", correct[0], f"{MARK} the implementation writer gets the report")
        self.assertIn("alias2()", correct[0], f"{MARK} its candidate holds the corrected tests")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented and corrected 1\n",
                         f"{MARK} the production correction is in the candidate")
        tests = [prompt for prompt in self.prompts("tests") if TEST_CORRECTION in prompt]
        self.assertEqual(len(tests), 1, f"{MARK} the test writer is called once for the review")
        for text in (TEST_ONLY, PRODUCTION):
            self.assertIn(text, tests[0], f"{MARK} the test writer gets the whole reason")
        self.assertNotIn(KEY, flow.data, f"{MARK} nothing waits after the round")
        self.assertNotIn(KEY, self.saved(), f"{MARK} nothing waits in the saved state")

    def test_the_waiting_step_is_saved_before_the_test_writer_runs(self):
        flow = self.start(mixed(TEST_ONLY, PRODUCTION))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.key_before_test_writer, [True],
                         f"{MARK} the implementation step is in the saved state when the test writer is called")

    def test_findings_that_name_only_test_files_take_todays_route(self):
        # A regression guard: passes before and after the change.
        flow = self.start(mixed(TEST_ONLY, BARE_TEST))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "final-review"], f"{MARK} only the test writer runs")
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")
        self.assertEqual(self.key_before_test_writer, [False], f"{MARK} nothing waits for the implementation writer")
        self.assertEqual(self.gates.calls.count("green"), 2, f"{MARK} one GREEN after the test correction")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one correction")

    def test_names_that_only_look_like_approved_files_are_not_named(self):
        # A regression guard: passes before and after the change. OldP.kt and P.kt.bak do not name P.kt.
        flow = self.start(mixed(LOOKALIKES))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "final-review"], f"{MARK} the finding is about tests alone")
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")

    def test_a_test_only_correction_after_a_mixed_one_leaves_no_waiting_step(self):
        code = [("CHANGES_REQUIRED", True, [TEST_ONLY, PRODUCTION]), ("CHANGES_REQUIRED", True, [BARE_TEST]),
                ("APPROVED", False, None)]
        flow = self.start(code)
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND + ["tests", "final-review"],
                         f"{MARK} a mixed round, then a test-only round")
        self.assertEqual(self.key_before_test_writer, [True, False], f"{MARK} only the mixed round waits")
        self.assertNotIn(KEY, flow.data, f"{MARK} no stale waiting step")
        self.assertEqual(self.counters(flow), (2, 2), f"{MARK} two corrections")


class ClassificationTest(MixedFixture):
    def to_the_implementation_writer(self, *findings):
        flow = self.start(mixed(*findings))
        _, error = self.drive(flow)
        self.finished(flow, error)
        correct = self.prompts("correct")
        self.assertEqual(len(correct), 1, f"{MARK} {findings[-1]!r} goes to the implementation writer")
        self.assertIn(findings[-1], correct[0], f"{MARK} the implementation writer is told {findings[-1]!r}")
        self.assertNotIn(TEST_ONLY, correct[0], f"{MARK} the finding about tests alone stays with the test writer")
        self.assertEqual(self.after_first_review(), ROUND, f"{MARK} one round with both writers")

    # Each variant names a test file and the production file in one finding: a missed production name would make
    # it a finding about tests alone, so no implementation writer would run and the no-file fallback hides nothing.
    def test_a_production_path_with_a_line_number(self):
        self.to_the_implementation_writer(
            TEST_ONLY, f"{legacy.TEST_PATH}:3 and {legacy.PROD_PATH}:7 disagree on the empty case")

    def test_a_bare_production_file_name(self):
        self.to_the_implementation_writer(TEST_ONLY, "T.kt:3 and P.kt disagree on the empty case")

    def test_a_finding_that_names_a_test_file_and_a_production_file(self):
        self.to_the_implementation_writer(MIXED)

    def test_a_finding_that_names_no_file(self):
        self.to_the_implementation_writer(NO_FILE)

    def test_a_production_path_at_the_end_of_a_sentence(self):
        self.to_the_implementation_writer(
            TEST_ONLY, f"{legacy.TEST_PATH} expects the empty case that is missing in {legacy.PROD_PATH}.")

    def test_a_file_name_with_a_line_number_at_the_end_of_a_sentence(self):
        self.to_the_implementation_writer(TEST_ONLY, "T.kt expects the empty case, see P.kt:12.")

    def test_a_production_path_with_a_leading_dot_slash(self):
        self.to_the_implementation_writer(
            TEST_ONLY, f"./{legacy.TEST_PATH} and ./{legacy.PROD_PATH} disagree on the empty case")

    def test_a_folder_named_as_the_test_file_is_not_the_test_file(self):
        # T.kt/README.md is another file: the finding names no approved file, so the implementation writer gets it.
        self.to_the_implementation_writer(TEST_ONLY, "T.kt/README.md does not describe the empty case")

    def test_the_test_file_name_in_another_folder_is_not_the_test_file(self):
        self.to_the_implementation_writer(TEST_ONLY, "notes/T.kt:3 is not a file of this task")

    def test_a_folder_named_as_the_production_file_is_not_the_production_file(self):
        flow = self.start(mixed("T.kt:3 does not cover what P.kt/notes.md says"))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "final-review"],
                         f"{MARK} P.kt/notes.md is not P.kt: the finding is about tests alone")

    def test_the_end_of_the_test_path_names_the_test_file(self):
        # A regression guard: passes before and after the change.
        end = "/".join(legacy.TEST_PATH.split("/")[-2:])
        flow = self.start(mixed(f"{end}:5 asserts nothing for the empty path"))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "final-review"],
                         f"{MARK} {end} is the approved test file: the finding is about tests alone")

    def scoped(self, implementation=(), context=()):
        """Approve more synthetic files before refinement: production files, and files that are only read."""
        for path in (*implementation, *context):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text("// synthetic\n")
        detail = self.providers.detail
        detail.update(paths=detail["paths"] + list(implementation) + list(context),
                      implementation_files=detail["implementation_files"] + list(implementation))

    def test_a_file_name_shared_by_a_test_file_and_a_production_file(self):
        # T.kt is the name of the approved test file and of an approved production file: the finding names both.
        self.scoped(implementation=["shop-dsl/src/main/kotlin/T.kt"])
        self.to_the_implementation_writer("T.kt:4 asserts nothing for the empty path")

    def test_a_finding_that_names_only_a_context_path(self):
        self.scoped(context=["shop-dsl/src/main/kotlin/Settings.kt"])
        self.to_the_implementation_writer("shop-dsl/src/main/kotlin/Settings.kt:3 is read without the empty case")

    def test_a_test_file_and_a_context_path_stay_with_the_test_writer(self):
        # A regression guard: passes before and after the change. A context path is no other approved file.
        self.scoped(context=["shop-dsl/src/main/kotlin/Settings.kt"])
        flow = self.start(mixed(f"{legacy.TEST_PATH}:5 does not cover what shop-dsl/src/main/kotlin/Settings.kt reads"))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ["tests", "final-review"], f"{MARK} the finding is about tests alone")
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")


class RedRouteTest(MixedFixture):
    def test_corrected_tests_are_shown_to_fail_again_before_the_production_correction(self):
        flow = self.start(mixed(TEST_ONLY, PRODUCTION), green=False)
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND, f"{MARK} both writers run in one round")
        self.assertEqual(self.gates.calls, ["red", "green", "red", "green"], f"{MARK} RED again, then one GREEN")
        self.assertEqual(len(self.at_correct), 1, f"{MARK} the implementation writer is called once")
        self.assertEqual(self.at_correct[0]["gates"], ["red", "green", "red"], f"{MARK} RED runs before it")
        self.assertEqual(self.at_correct[0]["production"], "implemented\n",
                         f"{MARK} the production changes set aside are back before it is called")
        self.assertEqual(self.moves(flow).count(("RED_VERIFICATION", "IMPLEMENTATION")), 2,
                         f"{MARK} RED leads to the implementation writer again")
        correct = self.prompts("correct")
        self.assertIn(PRODUCTION, correct[0], f"{MARK} the implementation writer gets the production finding")
        self.assertIn("alias2()", correct[0], f"{MARK} its candidate holds the corrected tests")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented and corrected 1\n",
                         f"{MARK} the production correction is in the candidate")
        for key in (KEY, "set_aside", "correction_reason"):
            self.assertNotIn(key, flow.data, f"{MARK} no {key} is left")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one correction in each counter")


class ResumeTest(MixedFixture):
    def test_a_pause_after_the_test_writer_resumes_with_the_implementation_writer(self):
        flow = self.waiting(self.start(mixed(TEST_ONLY, PRODUCTION)))
        self.assertIn(KEY, self.saved(), f"{MARK} the waiting step is saved before the test writer runs")
        _, error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the test writer delivers: {error}")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION", f"{MARK} the implementation writer is next")
        self.assertIn(KEY, self.saved(), f"{MARK} the step still waits after the pause")
        resumed = self.base.flow("F001")
        _, error = self.drive(resumed)
        self.finished(resumed, error)
        self.assertEqual(self.after_first_review(), ROUND, f"{MARK} the resume continues with the implementation writer")
        self.assertEqual(self.counters(resumed), (1, 1), f"{MARK} the resume counts no second correction")
        self.assertNotIn(KEY, self.saved(), f"{MARK} the step is removed once it delivered")

    def test_a_new_baseline_removes_the_waiting_step(self):
        flow = self.waiting(self.start(mixed(TEST_ONLY, PRODUCTION)))
        self.assertIn(KEY, flow.data, f"{MARK} the implementation step waits")
        policy = self.root / ".verrun/policies/architecture.md"
        policy.parent.mkdir(parents=True, exist_ok=True)
        policy.write_text((policy.read_text() if policy.is_file() else "") + "\nA changed rule.\n")
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(Blocked, "drifted", msg=f"{MARK} fixture: the baseline drifted"):
                flow.prepare()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm), f"{MARK} a new baseline is approved")
        self.assertNotIn(KEY, flow.data, f"{MARK} the new baseline removes the waiting step at once")
        self.assertNotIn(KEY, self.saved(), f"{MARK} the removal is saved with the new baseline, before any advance")
        _, error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} the task plans again: {error}")
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the plan is approved again")
        self.assertNotIn(KEY, flow.data, f"{MARK} the waiting step belongs to the replaced baseline")
        self.assertNotIn(KEY, self.saved(), f"{MARK} its removal is saved")


class EmptyAnswerTest(MixedFixture):
    def empty_round(self, green):
        self.empty_answer = True
        flow = self.start(mixed(TEST_ONLY, PRODUCTION), green=green)
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} fixture: the first final review is reached: {error}")
        output, error = self.drive(flow, "GREEN_VERIFICATION")
        self.assertIsNone(error, f"{MARK} an empty answer in this step is not the empty-correction stop: {error}")
        self.assertEqual(self.providers.count("correct"), 1, f"{MARK} the implementation writer was asked")
        self.assertEqual(flow.data["stage"], "GREEN_VERIFICATION", f"{MARK} the task goes on to GREEN")
        self.assertRegex(output, r"correct-\S*report\.md", f"{MARK} the report with the reason is shown")
        for key in (KEY, "final_review", "verified_candidate", "set_aside"):
            self.assertNotIn(key, flow.data, f"{MARK} no {key} is left after the empty answer")
        self.assertEqual(flow.data["edits"].get(legacy.PROD_PATH), "implemented\n",
                         f"{MARK} the production changes stay in the candidate")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one correction in each counter")
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(self.after_first_review(), ROUND, f"{MARK} the reviewer decides after one GREEN")

    def test_an_empty_answer_on_the_test_route_goes_to_green(self):
        self.empty_round(green=True)

    def test_an_empty_answer_on_the_red_route_goes_to_green(self):
        self.empty_round(green=False)


class OneQuestionTest(MixedFixture):
    def granted(self, flow):
        flow.grant(flow.planned_calls())

        def more(extra, reason, approved):
            self.asks.append({"calls": [(call["stage"], call["role"]) for call in extra],
                              "tests_started": self.providers.count("tests")})
            return True

        flow.more_calls = more
        return flow

    def expected(self, flow, *pairs):
        return [(stage, flow.call(stage, role)["role"]) for stage, role in pairs]

    def test_one_question_covers_both_writers_and_the_review(self):
        flow = self.granted(self.start(mixed(TEST_ONLY, PRODUCTION)))
        _, error = self.drive(flow)
        self.finished(flow, error)
        wanted = self.expected(flow, ("tests", "test_writer"), ("correct", flow.implementation_role()),
                               ("final-review", "code_reviewer"))
        self.assertEqual([ask["calls"] for ask in self.asks], [wanted],
                         f"{MARK} one question: test writer, implementation writer, final review")
        self.assertEqual(self.asks[0]["tests_started"], 1, f"{MARK} the question comes before the test writer starts")

    def test_a_second_mixed_round_asks_once_again(self):
        code = [("CHANGES_REQUIRED", True, [TEST_ONLY, PRODUCTION])] * 2 + [("APPROVED", False, None)]
        flow = self.granted(self.start(code))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual([[stage for stage, _ in ask["calls"]] for ask in self.asks], [ROUND, ROUND],
                         f"{MARK} each mixed round asks one question for all its calls")
        self.assertEqual(self.providers.count("correct"), 2, f"{MARK} the implementation writer runs in each round")

    def test_both_final_reviews_are_in_the_question_after_a_code_review_with_a_security_review(self):
        flow = self.granted(self.start(mixed(TEST_ONLY, PRODUCTION), risk="security"))
        _, error = self.drive(flow)
        self.finished(flow, error)
        wanted = self.expected(flow, ("tests", "test_writer"), ("correct", flow.implementation_role()),
                               ("final-review", "security_reviewer"), ("final-review", "code_reviewer"))
        self.assertEqual([ask["calls"] for ask in self.asks], [wanted],
                         f"{MARK} one question: both writers, the security review, then the code review")

    def test_a_security_review_that_asks_for_test_changes_feeds_the_same_round(self):
        flow = self.granted(self.start(security=mixed(TEST_ONLY, PRODUCTION), risk="security"))
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(len(self.asks), 1, f"{MARK} one question for the round")
        stages = [stage for stage, _ in self.asks[0]["calls"]]
        self.assertEqual(stages[:2], ["tests", "correct"], f"{MARK} both writers are in the question")
        self.assertTrue(stages[2:] and set(stages[2:]) == {"final-review"}, f"{MARK} then the final review(s): {stages}")
        self.assertEqual(self.after_first_review(), ["final-review", *ROUND, "final-review"],
                         f"{MARK} collect the code review, run both writers, then repeat both reviews")
        correct = self.prompts("correct")
        self.assertIn(PRODUCTION, correct[0], f"{MARK} the security review's production finding is corrected")


class CombinedReviewTest(MixedFixture):
    def candidate(self):
        flow = self.start(code=[("CHANGES_REQUIRED", False, [PRODUCTION]), ("APPROVED", False, None)],
                          security=mixed(TEST_ONLY), risk="security")
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error)
        return flow

    def test_both_reports_drive_one_correction_after_a_limit_stop_and_resume(self):
        flow = self.candidate()
        before = flow.calls_made()
        flow.call_limit = before + 2
        original = flow.invoke
        reviews = []

        def invoke(stage, role, *args, **kwargs):
            if stage == "final-review":
                reviews.append((role, flow.candidate_hash(), kwargs["context"]["Candidate diff"]))
            return original(stage, role, *args, **kwargs)

        flow.invoke = invoke
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual([entry[0] for entry in reviews], ["security_reviewer", "code_reviewer"])
        self.assertEqual(reviews[0][1:], reviews[1][1:])
        self.assertEqual(reviews[0][1], flow.data["verified_candidate"])
        self.assertEqual(self.counters(flow), (0, 0))
        self.assertNotIn("security_final_review", flow.data)
        saved = self.saved()["blocking_review"]["review"]
        self.assertEqual([entry["text"] for entry in saved["findings"]], [TEST_ONLY, PRODUCTION])
        self.assertEqual(saved["open_finding_ids"], ["SR-001", "CR-001"])
        self.assertTrue(saved["test_changes"])
        self.assertEqual(flow.read_artifact(saved["artifact"]).count("MIXED-SENTINEL"), 2)
        self.assertEqual(flow.calls_made(), before + 2)
        flow = self.base.flow("F001")
        flow.call_limit = before + 6
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(flow.calls_made(), before + 6)
        self.assertEqual(self.after_first_review(), ["final-review", *ROUND, "final-review"])
        self.assertEqual(self.counters(flow), (1, 1))
        self.assertEqual(self.gates.calls.count("green"), 2)
        for role in ("security_reviewer", "code_reviewer"):
            entries = flow.data["finding_registry"]["final"][role]["entries"]
            self.assertEqual([entry["status"] for entry in entries], ["resolved"])
        self.assertIn(TEST_ONLY, self.prompts("tests")[-1])
        self.assertIn(PRODUCTION, self.prompts("correct")[-1])
        self.assertNotIn(TEST_ONLY, self.prompts("correct")[-1])
        self.assertNotEqual(flow.data["verified_candidate"], reviews[0][1])

    def test_a_single_remaining_call_cannot_buy_the_second_review(self):
        flow = self.candidate()
        flow.call_limit = flow.calls_made() + 1
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(self.after_first_review(), [])
        self.assertEqual(flow.calls_made(), flow.call_limit)
        self.assertEqual(self.counters(flow), (0, 0))
        self.assertTrue(flow.data["blocking_review"]["security"])

    def test_drift_during_the_first_review_stops_before_the_second(self):
        flow = self.candidate()
        flow.call_limit = flow.calls_made() + 2
        original = flow.invoke

        def invoke(*args, **kwargs):
            review = original(*args, **kwargs)
            flow.data["edits"][legacy.PROD_PATH] += "stale\n"
            return review

        flow.invoke = invoke
        _, error = self.drive(flow)
        self.assertIsInstance(error, Blocked)
        self.assertIn("Verified candidate changed", str(error))
        self.assertEqual(self.providers.count("final-review"), 1)
        self.assertEqual(self.counters(flow), (0, 0))
        self.assertNotIn("security_final_review", flow.data)


class CallLimitTest(MixedFixture):
    def stopped(self, risk=None):
        """An automatic run whose limit is one call short of the mixed round: the task and its LimitReached."""
        flow = self.start(mixed(TEST_ONLY, PRODUCTION), green=False, risk=risk)
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} fixture: the first final review is reached: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} fixture: the final review is next")
        keys = ("corrections", "review_corrections", "edits", "set_aside")
        before = copy.deepcopy({key: flow.data.get(key) for key in keys})
        made, gates = flow.calls_made(), list(self.gates.calls)
        writers = (self.providers.count("tests"), self.providers.count("correct"))
        reviews = 2 if risk else 1
        # The final review(s) themselves, then both writers and the next review(s): one call short.
        flow.auto, flow.call_limit = True, made + reviews + 2
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached, f"{MARK} both writers and the review do not fit: {error}")
        self.assertEqual(flow.calls_made(), made + reviews, f"{MARK} only the final review(s) were made")
        self.assertEqual((self.providers.count("tests"), self.providers.count("correct")), writers,
                         f"{MARK} no writer was called")
        self.assertEqual(self.gates.calls, gates, f"{MARK} no RED or GREEN ran")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} the task stays at the final review")
        self.assertEqual(self.saved()["stage"], "FINAL_REVIEW", f"{MARK} the saved task stays at the final review")
        after = {key: flow.data.get(key) for key in keys}
        self.assertEqual(after, before, f"{MARK} counters and the full candidate are unchanged")
        self.assertNotIn("set_aside", flow.data, f"{MARK} no production change is set aside")
        self.assertNotIn("set_aside", self.saved(), f"{MARK} no set-aside change is saved")
        return flow, error

    def needed(self, flow, error):
        """The calls the limit stop says the task needs to go on."""
        spent = views.over_limit(flow, str(error), flow.calls_made())
        self.assertIsNotNone(spent, f"{MARK} the stop is read as a limit stop: {error}")
        return spent[1]

    def test_an_automatic_run_starts_nothing_when_the_limit_allows_only_one_writer(self):
        flow, error = self.stopped()
        self.assertEqual(self.needed(flow, error), 3,
                         f"{MARK} the resume needs the test writer, the implementation writer and the review")

    def test_the_limit_stop_counts_both_writers_and_both_reviews_with_a_security_review(self):
        flow, error = self.stopped("security")
        self.assertEqual(self.needed(flow, error), 4,
                         f"{MARK} the resume needs both writers, the security review and the code review")

    def test_the_limit_stop_counts_the_round_a_security_review_asked_for(self):
        # The security review that wants the changes is not saved with the task, so the stop cannot count from it.
        flow = self.start(security=mixed(TEST_ONLY, PRODUCTION), green=False, risk="security")
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} fixture: the first final review is reached: {error}")
        made = flow.calls_made()
        # Both reviews, then both writers and both reviews again: one call short.
        flow.auto, flow.call_limit = True, made + 2 + 3
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached, f"{MARK} both writers and both reviews do not fit: {error}")
        self.assertEqual(flow.calls_made(), made + 2, f"{MARK} both reviewers saw the verified candidate")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} the task stays at the final review")
        self.assertEqual(self.needed(flow, error), 4,
                         f"{MARK} the resume needs both writers, the security review and the code review")
        self.assertEqual(views.calls_needed(flow), 4, f"{MARK} the status counts the same round")
        flow.call_limit = made + 2 + 4
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(flow.calls_made(), made + 2 + 4, f"{MARK} the round was made within the higher limit")
        self.assertNotIn("refused_batch", self.saved(), f"{MARK} nothing is left of the refused round")


class ViewsTest(MixedFixture):
    def test_status_counts_both_writers_and_the_review(self):
        flow = self.waiting(self.start(mixed(TEST_ONLY, PRODUCTION)))
        self.assertEqual(views.roles_for(flow, "TEST_IMPLEMENTATION"), ["test_writer", "developer"],
                         f"{MARK} both writers make the next calls")
        self.assertEqual(views.calls_needed(flow), 3, f"{MARK} two writers and the final review")

    def test_status_counts_both_reviews_with_a_security_review(self):
        flow = self.waiting(self.start(mixed(TEST_ONLY, PRODUCTION), risk="security"))
        self.assertEqual(views.calls_needed(flow), 4, f"{MARK} two writers, the security and the code review")

    def test_the_implementation_step_and_red_verification_are_counted_as_today(self):
        # A regression guard: passes before and after the change.
        flow = self.waiting(self.start(mixed(TEST_ONLY, PRODUCTION)))
        flow.data[KEY] = {"reason": "Synthetic waiting step."}
        flow.data["stage"] = "IMPLEMENTATION"
        self.assertEqual(views.roles_for(flow, "IMPLEMENTATION"), ["developer"], f"{MARK} one writer is left")
        self.assertEqual(views.calls_needed(flow), 2, f"{MARK} the writer and the final review")
        flow.data["stage"] = "RED_VERIFICATION"
        self.assertEqual(views.roles_for(flow, "RED_VERIFICATION"), [], f"{MARK} RED is a build check")
        self.assertIsNone(views.calls_needed(flow), f"{MARK} RED makes no model call")


if __name__ == "__main__":
    unittest.main()
