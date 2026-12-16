"""The same failure of the same work stops the task before another model call; anything else gets its correction.

Everything runs against a synthetic repository with fake providers and fake gates: no model, no Maven.
"""
from contextlib import redirect_stdout
from io import StringIO
import unittest

from test_resilience import GREEN_FAILURE, RED_FAILURE, REVIEW, Fixture, GreenGates, RedGates, legacy
from verrun.core import Blocked
from verrun.intake import MAX_EDIT_CHARS
from verrun.workflow import failure_signature

MARK = "[F033 regression]"
PASS = [{"gate": "MAVEN-JAVA-21", "passed": True}]


def failing(record, **detail):
    """The scripted failure with other details of its one failed test."""
    return {**record, "failure_details": [{**record["failure_details"][0], **detail}]}


def refused(text):
    return [{"path": legacy.TEST_PATH, "before": "", "after": text * (MAX_EDIT_CHARS + 1)}]


class NoProgressTest(Fixture):
    def approved(self, gates, *, tests=(), production=(), budget=5, final=(), **detail):
        """A task with these gates and more corrections than it needs. tests and production: what the writers send
        on each call, None for the fixture's own answer, and the last one again after that."""
        self.base.cfg["verrun"]["max_correction_iterations"] = budget
        self.providers.detail.update(detail)
        self.gates = self.base.gates = gates
        original, final, given = self.providers.invoke, list(final), {"tests": list(tests), "correct": list(production),
                                                                      "implement": []}

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            answers = given.get(stage)
            answer = (answers.pop(0) if len(answers) > 1 else answers[0]) if answers else None
            if isinstance(answer, str):
                data.update(report="Corrected the implementation.\n", changes=[
                    {"path": legacy.PROD_PATH, "before": (cwd / legacy.PROD_PATH).read_text(), "after": answer}])
            elif answer:
                data["changes"] = [dict(change) for change in answer]
            if stage == "final-review" and final:
                data.update(verdict=final.pop(0), report=REVIEW)
            return result

        self.providers.invoke = invoke
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def green(self, runs, production, **options):
        return self.approved(GreenGates(runs), production=production, verification="green", red_suite=None, **options)

    def drive(self, flow):
        try:
            with redirect_stdout(StringIO()):
                flow.advance()
        except Blocked as error:
            return error
        return None

    def stopped(self, flow, stage, calls, *texts):
        """The task stops as no progress after this many calls of the stage, and a resume decides the same."""
        for attempt in ("first run", "resume"):
            error = self.drive(flow)
            self.assertIsInstance(error, Blocked, f"{MARK} {attempt}: the task stops")
            for text in ("No progress: ", "approve F001 --baseline", "cancel F001", *texts):
                self.assertIn(text, str(error), f"{MARK} {attempt}: the stop says why and what the owner can do")
            self.assertEqual(self.providers.count(stage), calls, f"{MARK} {attempt}: no model call after the repeat")
            flow = self.base.flow("F001")
        return error

    def test_the_same_tests_that_fail_the_same_way_stop_the_task(self):
        flow = self.approved(RedGates([failing(RED_FAILURE, message=f"was: <T@{address}> after {ms} ms in /work/red-workspace-{address}/x")
                                       for address, ms in (("1b6d3586", 12), ("7a81197d", 340), ("5ca881b5", 5))]))
        error = self.stopped(flow, "tests", 2, "the RED check fails the same way", "added")
        self.assertNotIn("--retry-agent", str(error), f"{MARK} that flag has no effect at a check")
        self.assertEqual(self.providers.count("implement"), 0, f"{MARK} a stop is never a pass")

    def test_another_failure_of_the_same_tests_gets_its_correction(self):
        flow = self.approved(RedGates([failing(RED_FAILURE, test=f"added {name}") for name in "abc"]))
        self.assertIsNone(self.drive(flow), f"{MARK} three different failures are three corrections")
        self.assertEqual(self.providers.count("tests"), 4, f"{MARK} and the fourth proposal passes")

    def test_a_candidate_that_goes_back_to_an_earlier_one_stops_the_task(self):
        flow = self.green([[GREEN_FAILURE]] * 9, ["second\n", "implemented\n"])
        self.stopped(flow, "correct", 2, "was checked before", "redaction")

    def test_changed_candidates_go_on_until_the_correction_limit(self):
        flow = self.green([[GREEN_FAILURE]] * 9, ["second\n", "third\n", "fourth\n", "fifth\n"], budget=3)
        error = self.drive(flow)
        self.assertIn("Correction limit reached", str(error), f"{MARK} the limit of today decides")
        self.assertEqual(self.providers.count("correct"), 3, f"{MARK} every changed candidate was checked")

    def test_the_same_candidate_with_another_failure_gets_its_correction(self):
        other = failing(GREEN_FAILURE, test="other")
        flow = self.green([[GREEN_FAILURE], [GREEN_FAILURE], [other], PASS], ["second\n", "implemented\n", "third\n"])
        self.assertIsNone(self.drive(flow), f"{MARK} a new failure is new information")
        self.assertEqual(self.providers.count("correct"), 3)

    def test_the_same_refused_test_edits_stop_the_task(self):
        flow = self.approved(RedGates([]), tests=[refused("x")])
        self.stopped(flow, "tests", 2, "the same refused edits", "--retry-agent")
        self.assertEqual(self.gates.calls, [], f"{MARK} nothing refused was checked")

    def test_other_edits_refused_for_the_same_reason_get_another_attempt(self):
        # The marker is in a comment: applying the proposal is refused, after the edits themselves were accepted.
        sent = [[{"path": legacy.TEST_PATH, "before": "    companion object {\n", "after":
                  f"    @Test\n    fun t{number}() {{ // [F001 regression]\n    }}\n\n    companion object {{\n"}] for number in (1, 2)]
        flow = self.approved(RedGates([]), tests=[*sent, None])
        self.assertIsNone(self.drive(flow), f"{MARK} two different proposals are two attempts")
        self.assertEqual(self.providers.count("tests"), 3)

    def test_the_ways_on_that_the_stop_names_work(self):
        def stop(gates, **options):
            self.setUp()
            flow = self.approved(gates, **options)
            self.assertIn("No progress", str(self.drive(flow)), f"{MARK} fixture: the task stopped")
            return flow

        flow = stop(RedGates([RED_FAILURE] * 2))
        self.assertIsNone(self.drive(flow), f"{MARK} the check passes once its outside cause is gone")
        self.assertEqual(self.providers.count("tests"), 2, f"{MARK} and no test was asked for again")

        flow = stop(RedGates([]), tests=[refused("x"), refused("x"), None])
        self.providers.retry_agent = True
        self.assertIsNone(self.drive(self.base.flow("F001")), f"{MARK} a new answer goes on")

        flow = stop(RedGates([RED_FAILURE] * 9))
        self.assertIn(flow.spec_path.relative_to(self.root).as_posix(), str(self.drive(flow)), f"{MARK} the file to edit")
        flow.spec_path.write_text(flow.spec_path.read_text() + "\nOne more detail.\n")
        _, output = self.cli("approve", "F001", "--baseline")
        self.assertEqual(self.state()["stage"], "BACKLOG", f"{MARK} a changed specification is refined: {output}")
        self.assertIn("run refine", output, f"{MARK} and the owner is told so")

    def test_other_refused_test_edits_get_another_attempt(self):
        flow = self.approved(RedGates([]), tests=[refused("x"), refused("y"), refused("z"), None])
        self.assertIsNone(self.drive(flow), f"{MARK} each refusal was of something new")
        self.assertEqual(self.providers.count("tests"), 4)

    def test_the_same_refused_production_edits_stop_the_task(self):
        flow = self.green([[GREEN_FAILURE]] * 9, ["x" * (MAX_EDIT_CHARS + 1)])
        self.stopped(flow, "correct", 2, "the same refused edits", "--retry-agent")

    def test_a_new_baseline_and_a_new_refinement_forget_earlier_failures(self):
        for start in ("baseline", "refinement"):
            with self.subTest(start):
                self.setUp()
                flow = self.approved(RedGates([RED_FAILURE] * 9))
                self.assertIn("No progress", str(self.drive(flow)), f"{MARK} fixture: the task stopped")
                if start == "refinement":
                    flow.require_refinement()
                else:
                    (self.root / "README.md").write_text("Unrelated documentation change\n")
                    with redirect_stdout(StringIO()):
                        with self.assertRaisesRegex(Blocked, "drifted"):
                            flow.prepare()
                        self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
                self.assertNotIn("failures_seen", flow.data, f"{MARK} the first failure under it gets its correction")

    def test_the_owner_can_check_the_same_candidate_again(self):
        flow = self.green([[GREEN_FAILURE], [GREEN_FAILURE], PASS], ["second\n"])
        with redirect_stdout(StringIO()):
            flow.advance(stop="IMPLEMENTATION")
            flow.advance(stop="GREEN_VERIFICATION")
            flow.advance(stop="IMPLEMENTATION")
            self.assertEqual(flow.data["corrections"], 1, f"{MARK} fixture: the first check failed")
            flow.recheck()
            flow.advance(stop="IMPLEMENTATION")
        self.assertEqual(flow.data["corrections"], 1, f"{MARK} the same failure is the correction it gave back")
        self.assertIsNone(self.drive(flow), f"{MARK} and the task goes on from it")

    def test_a_signature_leaves_out_only_what_differs_per_run(self):
        base = failure_signature([failing(GREEN_FAILURE, message="expected: <a> but was: <b@0x1f> in 12 ms")])
        self.assertEqual(base, failure_signature([failing(GREEN_FAILURE, message="expected: <a> but was: <b@0xAB> in 7 ms")]))
        for change in ({"message": "expected: <c> but was: <b@0x1f> in 12 ms"}, {"type": "Other"}, {"test": "other"},
                       {"suite": "pkg.U"}):
            self.assertNotEqual(base, failure_signature([failing(GREEN_FAILURE, **{
                "message": "expected: <a> but was: <b@0x1f> in 12 ms", **change})]), f"{MARK} {change}")
        record = failing(GREEN_FAILURE, message="expected: <a> but was: <b@0x1f> in 12 ms")
        for change in ({"gate": "OTHER"}, {"exit_code": 2}):
            self.assertNotEqual(base, failure_signature([{**record, **change}]), f"{MARK} {change}")
        self.assertEqual(base, failure_signature([{"gate": "DIFF-1", "passed": True}, record]), f"{MARK} what passed")
        for one, other in (("T@1b6d3586", "T@7a81197d"), ("/var/folders/ab/T/x.kt", "/var/folders/cd/T/x.kt"),
                           ("id 1b4e28ba-2fa1-11d2-883f-0016d3cca427", "id 6fa459ea-ee8a-3ca4-894e-db77e160355e"),
                           ("tmpabcd", "tmpefgh")):
            self.assertEqual(*(failure_signature([failing(GREEN_FAILURE, message=text)]) for text in (one, other)),
                             f"{MARK} {one} is another one in each run")


if __name__ == "__main__":
    unittest.main()
