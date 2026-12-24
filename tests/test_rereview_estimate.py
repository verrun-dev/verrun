"""The call estimate of a plan review counts the round the task is in: "rereview" once the plan is revised."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views


def flow(stage, planned, started, **data):
    data = {"stage": stage, "model_calls": {"planned": planned, "started": started, "extra": 0}, **data}
    return SimpleNamespace(data=data, review_roles=lambda: ["architect", "tester"], candidate_hash=lambda: "abc")


PLANNED = {"review": 2, "rereview": 2}


class RereviewEstimate(unittest.TestCase):
    def estimate(self, stage="PLAN_REVIEW", started=None, planned=PLANNED, **data):
        return views.call_estimate(flow(stage, planned, started or {}, **data))

    def test_one_rereview_left_after_the_first_round_is_spent(self):
        for stage in ("PLAN_REVIEW", "PLAN_READY"):
            with self.subTest(stage=stage):
                self.assertEqual(self.estimate(stage, {"review": 2, "rereview": 1}, review_round="rereview"),
                                 (1, False))

    def test_paused_task_reads_the_stage_it_resumes(self):
        self.assertEqual(self.estimate("PAUSED", {"review": 2, "rereview": 1}, review_round="rereview",
                                       resume_stage="PLAN_REVIEW"), (1, False))

    def test_untouched_rereview_needs_every_reviewer_and_never_more(self):
        self.assertEqual(self.estimate(started={"review": 2}, review_round="rereview"), (2, False))
        self.assertEqual(self.estimate(started={"review": 2}, planned={"review": 2, "rereview": 5},
                                       review_round="rereview"), (2, False))

    def test_finished_rereview_needs_nothing(self):
        self.assertEqual(self.estimate(started={"review": 2, "rereview": 2}, review_round="rereview"), (None, False))

    def test_first_round_and_a_state_without_a_round_count_review(self):
        for data in ({"review_round": "review"}, {}):
            with self.subTest(data=data):
                self.assertEqual(self.estimate(started={"review": 1}, **data), (1, False))
                self.assertEqual(self.estimate(started={"review": 2}, **data), (None, False))

    def test_exact_refused_round_comes_first(self):
        batch = {"stage": "PLAN_REVIEW", "calls": 3, "candidate": "abc"}
        self.assertEqual(self.estimate(started={"review": 2, "rereview": 1}, review_round="rereview",
                                       **{views.REFUSED_BATCH: batch}), (3, True))


if __name__ == "__main__":
    unittest.main()
