"""F081: under a typed --max-calls a corrective round starts only when its writer and the reviews that judge it fit.

Three kinds of round are checked: a single-writer correction after a final review, a plan revision, and a test
correction after a refused RED. The workflow runs with the fake agents and gates of test_resilience and the scripted
final reviews of test_mixed_findings: no model, network or provider CLI is used. No value here is credential-shaped.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as legacy
from test_mixed_findings import KEY, MixedFixture
from test_resilience import RED_FAILURE, RedGates
from verrun import views
from verrun.main import Auto
from verrun.workflow import LimitReached

MARK = "[F081 regression]"
PRODUCTION = f"{legacy.PROD_PATH} misses the empty case"
TEST_ONLY = f"{legacy.TEST_PATH}:12 asserts nothing"
PASSED = {"passed": True}


def review(verdict, tests=False, findings=None):
    return (verdict, tests, findings)


IMPLEMENTATION_ONLY = [review("CHANGES_REQUIRED", False, [PRODUCTION]), review("APPROVED")]


class RoundFixture(MixedFixture):
    def limit(self, flow, extra):
        """An automatic run that may make `extra` more calls than the task has made."""
        made = flow.calls_made()
        flow.auto, flow.call_limit = True, made + extra
        return made

    def refused(self, flow, error, stage, needed):
        """The round was refused at `stage`, and the stop and the status name the `needed` calls."""
        self.assertIsInstance(error, LimitReached, f"{MARK} the round does not fit the limit: {error}")
        self.assertEqual(flow.data["stage"], stage, f"{MARK} the task stays at {stage}")
        self.assertEqual(self.saved()["stage"], stage, f"{MARK} the saved task stays at {stage}")
        batch = self.saved().get("refused_batch") or {}
        self.assertEqual((batch.get("calls"), batch.get("stage")), (needed, stage),
                         f"{MARK} the refused round is saved with its calls and its stage")
        self.assertEqual(views.calls_needed(flow), needed, f"{MARK} the status names the {needed} calls of the round")
        spent = views.over_limit(flow, str(error), flow.calls_made())
        self.assertEqual(spent[1] if spent else None, needed, f"{MARK} the limit stop names the {needed} calls")

    def ran(self, flow, error, made, calls):
        self.finished(flow, error)
        self.assertEqual(flow.calls_made(), made + calls, f"{MARK} the round made exactly its {calls} calls")
        self.assertNotIn("refused_batch", self.saved(), f"{MARK} nothing is left of a refused round")

    def restored(self, flow, snapshot):
        """The task as saved in `snapshot`, loaded anew; the answers cached since then stay."""
        flow.data.clear()
        flow.data.update(copy.deepcopy(snapshot))
        flow.state.save()
        return self.base.flow("F001")


class SingleWriterTest(RoundFixture):
    def fast(self, code, granted=False):
        """A Fast task without a security review, run to its first final review. granted: the planned calls are
        recorded as approved with the scope, as a run from the command line does."""
        self.providers.detail.update(risk="low", pipeline="fast", verification="green", red_suite=None)
        self.final = {"code_reviewer": list(code), "security_reviewer": []}
        with redirect_stdout(StringIO()):
            flow = self.base.flow(self.base.register())
            flow.refine()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm), f"{MARK} fixture: scope approved")
            if granted:
                flow.grant(flow.planned_calls())
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} fixture: the final review is reached: {error}")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW", f"{MARK} fixture: the final review is next")
        self.assertFalse(flow.security_review(), f"{MARK} fixture: no security review")
        return flow

    def automatic(self, flow, extra):
        """An --auto --max-calls run: calls beyond the approved ones get the yes of the typed limit, as in main."""
        made = self.limit(flow, extra)
        auto = Auto(typed="verrun run F001 --auto", limit=flow.call_limit)
        flow.more_calls = auto.more(flow)
        flow.extra_allowed = lambda calls: auto.allows(flow, calls)
        return made

    def test_a_granted_run_starts_no_correction_beyond_the_approved_calls(self):
        flow = self.fast(IMPLEMENTATION_ONLY, granted=True)
        self.assertIn("model_calls", flow.data, f"{MARK} fixture: the approved calls are recorded")
        counters = self.counters(flow)
        # The final review itself, then the implementation writer and the final review: one call short.
        made = self.automatic(flow, 1 + 2 - 1)
        _, error = self.drive(flow)
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")
        self.assertEqual(flow.calls_made(), made + 1, f"{MARK} only the final review was made")
        self.assertEqual(self.counters(flow), counters, f"{MARK} the correction counts are unchanged")
        saved = self.saved()
        self.assertEqual((saved["corrections"], saved.get("review_corrections", 0)), counters,
                         f"{MARK} the saved correction counts are unchanged")
        self.assertEqual(flow.data["model_calls"]["extra"], 0, f"{MARK} no call beyond the approved is bought")
        self.refused(flow, error, "FINAL_REVIEW", 2)

    def test_a_granted_run_within_the_limit_runs_the_correction(self):
        # A regression guard: passes before and after the change.
        flow = self.fast(IMPLEMENTATION_ONLY, granted=True)
        made = self.automatic(flow, 1 + 2)
        _, error = self.drive(flow)
        self.ran(flow, error, made, 1 + 2)
        self.assertEqual(self.providers.count("correct"), 1, f"{MARK} the implementation writer corrected once")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one review correction")

    def test_one_call_short_starts_no_correction_on_the_fast_pipeline(self):
        flow = self.fast(IMPLEMENTATION_ONLY)
        counters = self.counters(flow)
        # The final review itself, then the implementation writer and the final review: one call short.
        made = self.limit(flow, 1 + 2 - 1)
        _, error = self.drive(flow)
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")
        self.assertEqual(flow.calls_made(), made + 1, f"{MARK} only the final review was made")
        self.assertEqual(self.counters(flow), counters, f"{MARK} the correction counts are unchanged")
        self.assertEqual(self.saved()["corrections"], counters[0], f"{MARK} the saved correction count is unchanged")
        self.refused(flow, error, "FINAL_REVIEW", 2)

    def test_a_limit_that_fits_runs_the_correction(self):
        # A regression guard: passes before and after the change.
        flow = self.fast(IMPLEMENTATION_ONLY)
        made = self.limit(flow, 1 + 2)
        _, error = self.drive(flow)
        self.ran(flow, error, made, 1 + 2)
        self.assertEqual(self.providers.count("correct"), 1, f"{MARK} the implementation writer corrected once")
        self.assertEqual(self.counters(flow), (1, 1), f"{MARK} one review correction")

    def test_a_security_review_is_counted_in_the_round(self):
        flow = self.start(IMPLEMENTATION_ONLY, risk="security")
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} fixture: the final review is reached: {error}")
        self.assertTrue(flow.security_review(), f"{MARK} fixture: the task has a security review")
        counters = self.counters(flow)
        # The security and the code review, then the writer and both reviews again: one call short.
        made = self.limit(flow, 2 + 3 - 1)
        _, error = self.drive(flow)
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")
        self.assertEqual(flow.calls_made(), made + 2, f"{MARK} only the two final reviews were made")
        self.assertEqual(self.counters(flow), counters, f"{MARK} the correction counts are unchanged")
        self.refused(flow, error, "FINAL_REVIEW", 3)

    def test_a_saved_correction_is_not_counted(self):
        # A regression guard: passes before and after the change.
        flow = self.fast(IMPLEMENTATION_ONLY)
        _, error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} fixture: the review asks for a correction: {error}")
        snapshot = copy.deepcopy(flow.data)
        _, error = self.drive(flow, "GREEN_VERIFICATION")
        self.assertIsNone(error, f"{MARK} fixture: the correction is made and saved: {error}")
        self.assertEqual(self.providers.count("correct"), 1, f"{MARK} fixture: one correction call")
        resumed = self.restored(flow, snapshot)
        self.assertEqual(resumed.data["stage"], "IMPLEMENTATION", f"{MARK} fixture: back before the correction")
        made = self.limit(resumed, 1)
        _, error = self.drive(resumed)
        self.ran(resumed, error, made, 1)
        self.assertEqual(self.providers.count("correct"), 1, f"{MARK} the saved correction is used, not bought")


class PlanRevisionTest(RoundFixture):
    def planning(self):
        """A Standard task with two plan reviewers whose first plan review asks for changes."""
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        with redirect_stdout(StringIO()):
            flow = self.base.flow(self.base.register())
            flow.refine()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm), f"{MARK} fixture: scope approved")
        _, error = self.drive(flow, "CHANGES_REQUIRED")
        self.assertIsNone(error, f"{MARK} fixture: the plan review asks for changes: {error}")
        self.assertEqual(flow.data["stage"], "CHANGES_REQUIRED", f"{MARK} fixture: the revision is next")
        self.assertEqual(len(flow.review_roles()), 2, f"{MARK} fixture: two plan reviewers")
        return flow

    def test_automatic_revision_accounts_for_approved_calls_still_to_come(self):
        flow = self.planning()
        used = self.limit(flow, 4)
        flow.grant(flow.planned_calls())
        allowance = flow.data["model_calls"]
        allowance["started"] = {"plan": 1, "review": 2}
        remaining = sum(allowance["planned"].values()) - 3
        self.assertEqual(remaining, 3)
        flow.data["autonomy"] = {"limit": flow.call_limit}
        auto = Auto("verrun run F001 --auto", flow.call_limit)
        flow.more_calls, flow.auto_flags = auto.more(flow), auto.flags
        flow.extra_allowed = lambda count: auto.allows(flow, count)
        _, error = self.drive(flow)
        self.assertIn("Waiting for your yes to 3 model calls", str(error))
        self.assertEqual(flow.calls_made(), used)
        self.assertEqual(self.providers.count("consolidate"), 0)
        self.assertEqual(allowance["extra"], 0)
        flow.data.update(stage="PAUSED", resume_stage="CHANGES_REQUIRED")
        flow.data["events"].append({"from": "CHANGES_REQUIRED", "to": "PAUSED", "note": str(error)})
        stop = views.budget_stop(flow, str(error), used)
        self.assertIsNotNone(stop)
        self.assertEqual(stop.needed, 6)
        self.assertIn(f"at least {used + 6} calls", stop.explanation())
        self.assertEqual(self.saved()["refused_batch"]["reserved"], remaining)
        self.assertTrue(views.following(flow, None)["commands"][0].endswith("--max-calls N"))
        self.assertIsNone(views.budget_stop(flow, str(error), used + 1))

    def test_one_call_short_starts_no_consolidation(self):
        flow = self.planning()
        revisions = flow.data["plan_revisions"]
        made = self.limit(flow, 3 - 1)
        _, error = self.drive(flow)
        self.assertEqual(self.providers.count("consolidate"), 0, f"{MARK} no consolidation is called")
        self.assertEqual(self.providers.count("rereview"), 0, f"{MARK} no rereview is called")
        self.assertEqual(flow.calls_made(), made, f"{MARK} no call was made")
        self.assertEqual(flow.data["plan_revisions"], revisions, f"{MARK} the revision count is unchanged")
        self.assertEqual(self.saved()["plan_revisions"], revisions, f"{MARK} the saved revision count is unchanged")
        self.refused(flow, error, "CHANGES_REQUIRED", 3)

    def test_a_limit_that_fits_runs_the_revision(self):
        # A regression guard: passes before and after the change.
        flow = self.planning()
        revisions = flow.data["plan_revisions"]
        made = self.limit(flow, 3)
        _, error = self.drive(flow)
        self.assertIsNone(error, f"{MARK} the revision and its reviews fit: {error}")
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the revised plan is reviewed")
        self.assertEqual(flow.calls_made(), made + 3, f"{MARK} the round made exactly its 3 calls")
        self.assertEqual(flow.data["plan_revisions"], revisions + 1, f"{MARK} one revision")
        self.assertNotIn("refused_batch", self.saved(), f"{MARK} nothing is left of a refused round")

    def test_a_saved_consolidation_is_not_counted(self):
        # A regression guard: passes before and after the change.
        flow = self.planning()
        snapshot = copy.deepcopy(flow.data)
        _, error = self.drive(flow, "PLAN_READY")
        self.assertIsNone(error, f"{MARK} fixture: the consolidation is made and saved: {error}")
        self.assertEqual(self.providers.count("consolidate"), 1, f"{MARK} fixture: one consolidation call")
        resumed = self.restored(flow, snapshot)
        made = self.limit(resumed, 2)
        _, error = self.drive(resumed)
        self.assertIsNone(error, f"{MARK} the saved consolidation is not counted: {error}")
        self.assertEqual(resumed.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the revised plan is reviewed")
        self.assertEqual(resumed.calls_made(), made + 2, f"{MARK} only the two rereviews were made")
        self.assertEqual(self.providers.count("consolidate"), 1, f"{MARK} the saved consolidation is used")


class RedCorrectionTest(RoundFixture):
    def red(self, outcomes, code=()):
        """A RED task with scripted RED checks and final reviews."""
        self.gates = self.base.gates = RedGates(outcomes)
        return self.start(code, green=False)

    def at_red(self, flow, *stops):
        for stop in stops:
            _, error = self.drive(flow, stop)
            self.assertIsNone(error, f"{MARK} fixture: the run reaches {stop}: {error}")
        self.assertEqual(flow.data["stage"], "RED_VERIFICATION", f"{MARK} fixture: RED is next")
        return flow

    def stopped_at_red(self, flow, needed):
        corrections, tests = flow.data.get("red_corrections", 0), self.providers.count("tests")
        made = self.limit(flow, needed - 1)
        _, error = self.drive(flow)
        self.assertEqual(self.providers.count("tests"), tests, f"{MARK} no test writer is called")
        self.assertEqual(flow.calls_made(), made, f"{MARK} no call was made")
        self.assertEqual(flow.data.get("red_corrections", 0), corrections, f"{MARK} the RED count is unchanged")
        self.assertEqual(self.saved().get("red_corrections", 0), corrections,
                         f"{MARK} the saved RED count is unchanged")
        self.refused(flow, error, "RED_VERIFICATION", needed)

    def test_one_call_short_starts_no_test_correction(self):
        flow = self.at_red(self.red([RED_FAILURE]), "RED_VERIFICATION")
        self.assertFalse(flow.data["edits"].get(legacy.PROD_PATH), f"{MARK} fixture: no implementation yet")
        self.stopped_at_red(flow, 3)
        self.assertEqual(self.providers.count("implement"), 0, f"{MARK} no implementation writer is called")

    def test_a_limit_that_fits_runs_the_test_correction(self):
        # A regression guard: passes before and after the change.
        flow = self.at_red(self.red([RED_FAILURE]), "RED_VERIFICATION")
        made = self.limit(flow, 3)
        _, error = self.drive(flow)
        self.ran(flow, error, made, 3)
        self.assertEqual(self.providers.count("tests"), 2, f"{MARK} the test writer corrected once")
        self.assertEqual(flow.data["red_corrections"], 1, f"{MARK} one RED correction")

    def test_an_implementation_set_aside_is_not_counted_again(self):
        flow = self.at_red(self.red([PASSED, RED_FAILURE], [review("CHANGES_REQUIRED", True, [TEST_ONLY]),
                                                            review("APPROVED")]),
                           "FINAL_REVIEW", "RED_VERIFICATION")
        self.assertIn("set_aside", flow.data, f"{MARK} fixture: the implementation is set aside")
        self.assertNotIn(KEY, flow.data, f"{MARK} fixture: no implementation step waits")
        # The test writer and the final review: the implementation is returned, not written again.
        self.stopped_at_red(flow, 2)

    def test_a_waiting_implementation_step_counts_the_implementation_writer(self):
        flow = self.at_red(self.red([PASSED, RED_FAILURE], [review("CHANGES_REQUIRED", True, [TEST_ONLY, PRODUCTION]),
                                                            review("APPROVED")]),
                           "FINAL_REVIEW", "RED_VERIFICATION")
        self.assertIn(KEY, flow.data, f"{MARK} fixture: the implementation step waits")
        corrections = self.counters(flow)
        self.stopped_at_red(flow, 3)
        self.assertEqual(self.providers.count("correct"), 0, f"{MARK} no implementation writer is called")
        self.assertEqual(self.counters(flow), corrections, f"{MARK} the correction counts are unchanged")

    def test_a_saved_test_correction_is_not_counted(self):
        flow = self.at_red(self.red([RED_FAILURE]), "RED_VERIFICATION")
        _, error = self.drive(flow, "TEST_IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} fixture: RED sends the tests back: {error}")
        snapshot = copy.deepcopy(flow.data)
        self.assertEqual(snapshot.get("round_check"), "red",
                         f"{MARK} the round is checked again where the test writer is called")
        _, error = self.drive(flow, "RED_VERIFICATION")
        self.assertIsNone(error, f"{MARK} fixture: the corrected tests are made and saved: {error}")
        tests = self.providers.count("tests")
        resumed = self.restored(flow, snapshot)
        # The implementation writer and the final review; the saved test correction is no call.
        made = self.limit(resumed, 2)
        _, error = self.drive(resumed)
        self.ran(resumed, error, made, 2)
        self.assertEqual(self.providers.count("tests"), tests, f"{MARK} the saved test correction is used")

    def test_a_retry_after_a_rejected_proposal_is_not_refused(self):
        # A regression guard: passes before and after the change. Only the round after RED is checked as a whole.
        flow = self.at_red(self.red([RED_FAILURE]), "RED_VERIFICATION")
        tests = self.providers.count("tests")
        self.providers.marker_in_comment = True  # the next test answer is refused before any build
        self.providers.after_tests = lambda: setattr(self.providers, "marker_in_comment", False)
        made = self.limit(flow, 3)
        _, error = self.drive(flow)
        self.assertEqual(self.providers.count("tests"), tests + 2,
                         f"{MARK} the test writer is asked again after the refused proposal")
        self.assertEqual(flow.data["red_corrections"], 2, f"{MARK} the RED and the refused proposal each count once")
        self.assertNotIn("refused_batch", self.saved(), f"{MARK} the retry is not refused as a round")
        self.assertLessEqual(flow.calls_made(), made + 3, f"{MARK} no call passes the limit")


if __name__ == "__main__":
    unittest.main()
