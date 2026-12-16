"""A writer's answer with a correctable error in its edits goes back to the writer; an unsafe one stops the task.

Everything runs against a synthetic repository with fake providers and fake gates: no model, no Maven.
Credential-shaped text is put together when the tests run, so no source or saved answer of ours holds one.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest

from test_resilience import Fixture, legacy
from verrun.core import Blocked
from verrun.intake import MAX_EDIT_CHARS, MAX_EDIT_HUNKS
from verrun.workflow import LimitReached, Rejected

MARK = "[F027 regression]"
LARGE = "x" * (MAX_EDIT_CHARS + 1)
BUDGET = legacy.CFG["verrun"]["max_correction_iterations"]


def secret():
    return "Bearer " + "synthetic" * 4


def oversized(path):
    return [{"path": path, "before": "", "after": LARGE}]


def each_oversized(path, count=20):
    """Answers that are refused for the same reason and differ: the same edits twice would be no progress."""
    return [[{"path": path, "before": f"{number}\n", "after": LARGE}] for number in range(10, 10 + count)]


def too_many(path):
    return [{"path": path, "before": f"line {number}", "after": "x"} for number in range(MAX_EDIT_HUNKS + 1)]


def wrong_keys(path):
    return [{"path": path, "old": "", "new": "x"}]


CORRECTABLE = {
    "oversized": (oversized, f"has {len(LARGE)} characters (limit {MAX_EDIT_CHARS})"),
    "too many hunks": (too_many, "Too many edit hunks"),
    "wrong keys": (wrong_keys, "Use exactly path, before and after for edits"),
}


class RejectedAnswerTest(Fixture):
    def approved(self, stage, answers):
        """An approved RED task whose writer of this stage first returns the given changes, one list per call."""
        answers, original = list(answers), self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == stage and answers:
                edit = answers.pop(0)
                if callable(edit):
                    edit(result.data)
                else:
                    result.data["changes"] = edit
            return result

        self.providers.invoke = invoke
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def drive(self, flow, stop=None):
        """Advance the task; the stop it ends with, or None."""
        try:
            with redirect_stdout(StringIO()):
                flow.advance(stop=stop)
        except (Blocked, LimitReached) as error:
            return error
        return None

    def records(self, flow, stage):
        return [json.loads(path.read_text()) for path in flow.state.directory.glob(f"{stage}-*/result.json")]

    def saved(self, flow):
        return len(list((flow.state.directory / "deliverables").glob("*.json")))

    def test_a_correctable_test_proposal_returns_to_the_test_writer(self):
        for name, (changes, reason) in CORRECTABLE.items():
            with self.subTest(name):
                self.setUp()
                flow = self.approved("tests", [changes(legacy.TEST_PATH)])
                before = flow.calls_made()
                error = self.drive(flow, "IMPLEMENTATION")
                self.assertIsNone(error, f"{MARK} the test writer gets another attempt: {error}")
                self.assertEqual(flow.data["stage"], "IMPLEMENTATION", f"{MARK} the corrected tests failed as expected")
                self.assertEqual(self.providers.count("tests"), 2, f"{MARK} one answer was refused, one accepted")
                self.assertEqual(flow.calls_made(), before + 2, f"{MARK} the refused call is counted")
                self.assertEqual(flow.data["red_corrections"], 1, f"{MARK} the refusal used one correction")
                self.assertIn(reason, self.providers.inputs[-1], f"{MARK} the writer is told what was wrong")
                failures = [record["failure"] for record in self.records(flow, "tests") if "failure" in record]
                self.assertEqual(len(failures), 1, f"{MARK} one run failed")
                self.assertIn(reason, failures[0], f"{MARK} the run keeps the reason")
                self.assertNotIn(LARGE, flow.data["edits"][legacy.TEST_PATH], f"{MARK} nothing refused is applied")
                self.assertIn("redaction()", flow.data["edits"][legacy.TEST_PATH], f"{MARK} the valid answer is applied")

    def test_a_correctable_implementation_returns_to_the_developer(self):
        for name, (changes, reason) in CORRECTABLE.items():
            with self.subTest(name):
                self.setUp()
                flow = self.approved("implement", [changes(legacy.PROD_PATH)])
                before = flow.calls_made()
                error = self.drive(flow)
                self.assertIsNone(error, f"{MARK} the developer gets another attempt: {error}")
                self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task goes on")
                self.assertEqual(self.providers.count("implement"), 2, f"{MARK} one answer was refused, one accepted")
                self.assertEqual(flow.calls_made(), before + 4, f"{MARK} tests, two implementations, final review")
                self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n", f"{MARK} only the valid answer")
                told = [prompt for prompt in self.providers.inputs if "Refused proposal 1 of" in prompt]
                self.assertEqual(len(told), 1, f"{MARK} the developer is told once")
                self.assertIn(reason, told[0], f"{MARK} with the exact reason")

    def test_the_test_writers_corrections_are_bounded_and_a_resume_buys_no_more(self):
        flow = self.approved("tests", each_oversized(legacy.TEST_PATH))
        for attempt in ("first run", "resume"):
            error = self.drive(flow)
            self.assertIsInstance(error, Blocked, f"{MARK} {attempt}: the corrections are used up")
            self.assertIn(f"RED assertion was not demonstrated after {BUDGET} test correction(s)", str(error),
                          f"{MARK} {attempt}: the limit that exists today")
            self.assertEqual(self.providers.count("tests"), BUDGET + 1, f"{MARK} {attempt}: the first answer and {BUDGET}")
            self.assertEqual(flow.data["red_corrections"], BUDGET, f"{MARK} {attempt}: no correction past the limit")
            self.assertNotIn(legacy.TEST_PATH, flow.data["edits"], f"{MARK} {attempt}: nothing is applied")

    def test_the_developers_attempts_are_bounded_and_a_resume_buys_no_more(self):
        flow = self.approved("implement", each_oversized(legacy.PROD_PATH))
        for attempt in ("first run", "resume"):
            error = self.drive(flow)
            self.assertIsInstance(error, Blocked, f"{MARK} {attempt}: the attempts are used up")
            self.assertIn(f"The controller refused {BUDGET + 1} implementation proposals", str(error),
                          f"{MARK} {attempt}: the limit that exists today")
            self.assertEqual(self.providers.count("implement"), BUDGET + 1, f"{MARK} {attempt}: no call past the limit")
            self.assertNotIn(legacy.PROD_PATH, flow.data["edits"], f"{MARK} {attempt}: nothing is applied")

    def test_a_refused_answer_does_not_get_past_the_call_limit(self):
        flow = self.approved("tests", each_oversized(legacy.TEST_PATH))
        flow.call_limit = flow.calls_made() + 1
        error = self.drive(flow)
        self.assertIsInstance(error, LimitReached, f"{MARK} the second attempt needs a call that is not there")
        self.assertEqual(self.providers.count("tests"), 1, f"{MARK} no call past --max-calls")
        flow.call_limit += 1
        flow.data["edits"].clear()
        self.drive(flow)
        self.assertEqual(self.providers.count("tests"), 2, f"{MARK} a resume goes on with the correction, not from the start")

    def test_an_interruption_before_the_correction_is_counted_replays_the_refused_answer_once(self):
        flow = self.approved("tests", [oversized(legacy.TEST_PATH)])
        retry, flow.retry_tests = flow.retry_tests, None  # the process ends here: nothing is counted or saved
        with self.assertRaises(TypeError), redirect_stdout(StringIO()):
            flow.advance()
        flow.retry_tests = retry
        error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the resume goes on: {error}")
        self.assertEqual(self.providers.count("tests"), 2, f"{MARK} the refused answer is not bought again")
        self.assertEqual(flow.data["red_corrections"], 1, f"{MARK} its correction is counted once")

    def stopped(self, stage, change):
        """The stop after one answer that must not be retried; nothing is saved or applied."""
        self.setUp()
        role = {"tests": legacy.TEST_PATH, "implement": legacy.PROD_PATH}[stage]
        flow = self.approved(stage, [change] * 20)
        self.assertIsNone(self.drive(flow, {"tests": "TEST_IMPLEMENTATION", "implement": "IMPLEMENTATION"}[stage]))
        saved, calls = self.saved(flow), self.providers.count(stage)
        error = self.drive(flow)
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops")
        self.assertNotIsInstance(error, Rejected, f"{MARK} the stop is not one a writer can correct: {error}")
        self.assertEqual(self.providers.count(stage), calls + 1, f"{MARK} no second attempt")
        self.assertEqual(self.saved(flow), saved, f"{MARK} the answer is not saved")
        self.assertNotIn(role, flow.data["edits"], f"{MARK} nothing is applied")
        return flow, error

    def test_unsafe_answers_stop_the_task_also_with_a_correctable_error(self):
        for stage, path in (("tests", legacy.TEST_PATH), ("implement", legacy.PROD_PATH)):
            hunk = {"path": path, "before": "", "after": "x"}
            unsafe = {
                "outside the scope": ([{**hunk, "path": "src/other.py"}], "src/other.py is not a file approved"),
                "outside the scope, wrong keys": ([{"path": "src/other.py", "new": "x"}], "src/other.py is not a file"),
                "credential": ([{**hunk, "after": "first\n" + secret()}], f"Credential-shaped patch data: {path} (after, line 2)"),
                "credential in a list": ([{**hunk, "after": ["x", [secret()]]}], f"{path} (after, line 1)"),
                "credential under a wrong key": ([{**hunk, "new": secret()}], f"{path} (unexpected key, line 1)"),
                "credential as a key": ([{**hunk, secret(): "x"}], f"{path} (key, line 1)"),
                "credential outside an edit": ([secret()], "an edit without a path (unexpected text, line 1)"),
                "credential as a path": ([{**hunk, "path": secret()}], "[redacted] is not a file approved"),
            }
            for name, (changes, reason) in unsafe.items():
                for extra in ([], oversized(path), too_many(path)):
                    with self.subTest(stage=stage, unsafe=name, correctable=len(extra)):
                        flow, error = self.stopped(stage, extra + changes)
                        self.assertIn(reason, str(error), f"{MARK} the unsafe part is what stops it")
                        kept = json.dumps([self.records(flow, stage), str(error)], ensure_ascii=False)
                        kept += "".join(self.providers.inputs) + "".join(
                            found.read_text() for found in flow.state.directory.rglob("*.json"))
                        self.assertFalse(secret() in kept, f"{MARK} the credential is in no message, prompt or record")

    def test_an_unusable_answer_stops_the_task_also_with_a_correctable_error(self):
        # Each of these was retried, or ended the process without a recorded stop, and every resume bought new calls.
        half = json.loads('"\\ud800"')
        hunk = {"path": legacy.PROD_PATH, "before": "", "after": "x"}
        unusable = {"verdict of a review": ({"verdict": "APPROVED"}, "Invalid agent verdict"),
                    "verdict that gives up": ({"verdict": "BLOCKED"}, "Invalid agent verdict"),
                    "verdict of another type": ({"verdict": ["DELIVERED"]}, "Invalid agent verdict"),
                    "half a surrogate pair": ({"changes": [{**hunk, "new": half}]}, "not valid Unicode"),
                    "half a pair in a good edit": ({"changes": [{**hunk, "after": half}]}, "not valid Unicode"),
                    "half a pair in the report": ({"report": half}, "not valid Unicode")}
        for name, (fields, reason) in unusable.items():
            with self.subTest(name):
                flow, error = self.stopped(
                    "implement", lambda data: data.update({"changes": oversized(legacy.PROD_PATH), **fields}))
                self.assertIn(reason, str(error), f"{MARK} the stop names the reason")
                self.assertEqual(flow.data["stage"], "IMPLEMENTATION", f"{MARK} the task can be resumed")
                self.drive(flow)
                self.assertEqual(self.providers.count("implement"), 2, f"{MARK} a resume asks once, not once per attempt")

    def test_a_path_through_a_symlink_stops_the_task_also_with_an_oversized_hunk(self):
        flow = self.approved("implement", [])
        target = self.root / legacy.PROD_PATH
        moved = target.parent.with_name("moved")
        target.parent.rename(moved)
        target.parent.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(Blocked) as caught:
            flow.refuse_unsafe_changes(oversized(legacy.PROD_PATH), [legacy.PROD_PATH])
        self.assertIn("Symlink is outside Verrun scope", str(caught.exception), f"{MARK} the path is the reason")
        self.assertNotIsInstance(caught.exception, Rejected, f"{MARK} no writer can correct it")

    def test_a_wrong_binding_stops_the_task_also_with_an_oversized_hunk(self):
        for field in ("task_id", "stage"):
            with self.subTest(field):
                def altered(data):
                    data.update({field: "other"}, changes=oversized(legacy.TEST_PATH))
                error = self.stopped_by(altered)
                self.assertIn("Deliverable fields or task/input hashes differ", str(error), f"{MARK} the binding decides")

    def stopped_by(self, altered):
        self.setUp()
        flow = self.approved("tests", [])
        scripted = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = scripted(role, model, prompt, cwd, schema)
            if result.data["stage"] == "tests":
                altered(result.data)
            return result

        self.providers.invoke = invoke
        error = self.drive(flow)
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops")
        self.assertNotIsInstance(error, Rejected, f"{MARK} no writer can correct it: {error}")
        self.assertEqual(self.providers.count("tests"), 1, f"{MARK} no second attempt")
        return error

    def test_a_stage_that_changes_no_files_stops_on_any_edit(self):
        for changes, reason in ((oversized(legacy.PROD_PATH), "This stage changes no files"),
                                ({}, "not a list"), ("", "not a list"), ("text", "not a list")):
            with self.subTest(changes=str(changes)[:40]):
                with self.assertRaises(Blocked) as caught:
                    self.setUp()
                    self.approved("plan", [changes])
                self.assertIn(reason, str(caught.exception), f"{MARK} the stop says what was wrong")
                self.assertNotIsInstance(caught.exception, Rejected, f"{MARK} nothing to correct")

    def test_deeply_nested_edits_are_read_to_the_bottom(self):
        nested = secret()
        for _ in range(5000):
            nested = [nested]
        flow = self.approved("implement", [])
        with self.assertRaisesRegex(Blocked, "Credential-shaped patch data"):
            flow.refuse_unsafe_changes([{"path": legacy.PROD_PATH, "before": "", "after": nested}], [legacy.PROD_PATH])


if __name__ == "__main__":
    unittest.main()
