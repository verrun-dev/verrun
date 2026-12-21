"""A refused round explains its cost without granting calls or suggesting a command to run."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views
from verrun.call_budget import LimitReached
from verrun.core import Blocked


class BudgetHintTest(unittest.TestCase):
    def render(self, *, candidate="same", stage="GREEN_VERIFICATION", calls=3, used=16, limit=18, reason=None, budget_stop=True):
        data = {"stage": "PAUSED", "resume_stage": "GREEN_VERIFICATION", "autonomy": {"limit": limit},
                "refused_batch": {"calls": calls, "candidate": candidate, "stage": stage}}
        before = deepcopy(data)
        flow = SimpleNamespace(task={"id": "F002"}, data=data, candidate_hash=lambda: "same")
        info = {"id": "F002", "stage": "PAUSED", "model_calls": {"total": used},
                "stopped": reason or str(LimitReached(16, 18)), "next": {"text": "", "commands": []}}
        with patch.object(views, "safe_text", return_value="Saved"):
            _, lines, commands, _ = views.stop_block(flow, info)[-1]
        self.assertEqual(data, before)
        if budget_stop:
            self.assertTrue(commands[0].endswith("resume F002 --auto --max-calls N"))
        else:
            self.assertEqual(commands, [])
        return " ".join(lines)

    def test_refused_round_shows_minimum_total_and_keeps_limit_with_owner(self):
        text = self.render()
        self.assertIn("This round needs a total of at least 19 calls", text)
        self.assertIn("Raising the limit is your decision.", text)
        self.assertNotIn("--max-calls 19", text)

    def test_stale_or_invalid_round_cannot_supply_a_minimum(self):
        for change in (dict(candidate="old"), dict(stage="IMPLEMENTATION"), dict(calls=0),
                       dict(calls=-1), dict(calls=True), dict(calls="3"), dict(used=17), dict(limit=24)):
            with self.subTest(change=change):
                self.assertNotIn("at least", self.render(**change))

    def test_missing_candidate_does_not_crash_a_pause_or_claim_a_minimum(self):
        def unavailable():
            raise Blocked("candidate cannot be read")

        flow = SimpleNamespace(data={"edits": {"src/a.py": "change"}, "verified_candidate": "before"},
                               candidate_hash=unavailable)
        with patch.object(views, "commit_lookup", return_value=(None, True)):
            text = views.safe_text(flow)
        self.assertIn("evidence are saved", text)
        self.assertNotIn("checks passed", text)

    def test_extra_call_pause_uses_the_whole_matching_round_instead_of_just_one_call(self):
        reason = "Waiting for your yes to 1 model call beyond the 8 approved with the scope: correct by developer"
        text = self.render(reason=reason)
        self.assertIn("This round needs a total of at least 19 calls", text)
        self.assertIn("Current limit: 18.", text)
        self.assertNotIn("at least", self.render(reason=reason, candidate="old", budget_stop=False))
        self.assertNotIn("at least", self.render(reason=reason, limit=22, budget_stop=False))

    def test_reserved_tail_for_a_fast_retry_and_stale_reservation(self):
        reason = "Waiting for your yes to 1 model call beyond the 3 approved with the scope"
        for stage, used in (("TEST_IMPLEMENTATION", 2), ("IMPLEMENTATION", 3)):
            with self.subTest(stage=stage):
                batch = dict(stage=stage, candidate="same", used=used, calls=1, limit=4, reserved=4-used)
                flow = SimpleNamespace(data=dict(stage="PAUSED", resume_stage=stage,
                                                 autonomy={"limit": 4}, refused_batch=batch),
                                       candidate_hash=lambda: "same")
                self.assertIn("at least 5 calls", views.budget_stop(flow, reason, used).explanation())
                for invalid in (False, -1, "1"):
                    batch["reserved"] = invalid
                    self.assertIsNone(views.budget_stop(flow, reason, used))
