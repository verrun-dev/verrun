"""Pure tests for stop_decisions.continuation_decision and its hard safety ceilings."""
from pathlib import Path
import sys
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))

from verrun.task_views import stop_decisions as sd
from verrun.task_views.stop_decisions import Continuation, MAX_AUTO_CONTINUATIONS, Stop, continuation_decision


class StopAutonomyDecisionTest(unittest.TestCase):
    def test_approvals_drift_scope_attention_limits_and_cancellations_always_require_owner(self):
        cases = (
            (Stop("FINAL_APPROVAL_REQUIRED", approval="final"), "approval_never_automated"),
            (Stop("PLAN_APPROVAL_REQUIRED", approval="plan"), "approval_never_automated"),
            (Stop("REFINED", approval="scope"), "approval_never_automated"),
            (Stop("BLOCKED", drift=True, reason="codex: quota"), "baseline_drift_requires_owner"),
            (Stop("BLOCKED", requires_limit=True, reason="codex: quota"), "call_ceiling_exceeded"),
            (Stop("BLOCKED", pending_scope=True, reason="codex: quota"), "scope_extension_requires_owner"),
            (Stop("BLOCKED", attention="locked", reason="codex: quota"), "attention_requires_owner"),
            (Stop("BLOCKED", limit="correction", reason="Correction limit reached"), "limit_never_raised"),
            (Stop("BLOCKED", limit="plan", reason="Plan revision limit reached"), "limit_never_raised"),
            (Stop("CANCELLED", hand_delivered=True), "task_cancelled"),
            (Stop("CANCELLED", reason="Requested from terminal"), "task_cancelled"),
            (Stop("PAUSED", reason="Interrupted by owner; saved checkpoint"), "owner_interrupted"),
            (Stop("PAUSED", reason="Requested from terminal"), "owner_interrupted"),
        )
        for stop, expected_condition in cases:
            with self.subTest(stop=stop):
                decision = continuation_decision(
                    stop,
                    calls_remaining_in_allowance=10,
                    preapproved_extra_calls=10,
                    calls_needed=1,
                    quota_state="lifted",
                    consented_other_providers=("claude",),
                    cross_provider_required=False,
                )
                self.assertIsInstance(decision, Continuation)
                self.assertEqual(decision.category, "owner_required")
                self.assertIsNone(decision.action)
                self.assertEqual(decision.condition, expected_condition)

    def test_continuation_cap_stops_every_automatic_path(self):
        quota = Stop("BLOCKED", reason="codex: quota")
        decision = continuation_decision(
            quota,
            quota_state="lifted",
            auto_continuations_used=MAX_AUTO_CONTINUATIONS,
        )
        self.assertEqual(decision.category, "owner_required")
        self.assertEqual(decision.condition, "continuation_cap_reached")

    def test_quota_paths(self):
        quota = Stop("BLOCKED", reason="codex: quota")
        self.assertEqual(continuation_decision(quota, quota_state="lifted",
                                               calls_remaining_in_allowance=1).action, "resume_after_quota")
        self.assertEqual(continuation_decision(quota, quota_state="wait_until").action, "wait_for_quota")
        sw = continuation_decision(
            quota, quota_state="wait", consented_other_providers=("claude",), cross_provider_required=False,
            calls_remaining_in_allowance=1
        )
        self.assertEqual((sw.category, sw.action), ("autonomous", "switch_consented_provider"))
        blocked = continuation_decision(
            quota, quota_state="wait", consented_other_providers=("claude",), cross_provider_required=True,
            calls_remaining_in_allowance=1
        )
        self.assertEqual((blocked.category, blocked.condition), ("owner_required", "quota_reset_unknown"))
        self.assertEqual(continuation_decision(quota, quota_state="wait").category, "owner_required")

    def test_no_model_call_on_zero_or_invalid_budget_and_no_override_of_hard_cap(self):
        quota = Stop("BLOCKED", reason="codex: quota")
        for state in ("lifted", "wait"):
            for remaining, needed in ((0, None), (1, 2), (1, 0), (1, -1), (True, 1), (1, "1")):
                with self.subTest(state=state, remaining=remaining, needed=needed):
                    d = continuation_decision(quota, quota_state=state, consented_other_providers=("claude",),
                                              cross_provider_required=False, calls_remaining_in_allowance=remaining,
                                              calls_needed=needed, preapproved_extra_calls=8)
                    self.assertIsNone(d.action)
        timeout = Stop("FAILED", reason="gemini: timeout")
        for request in (dict(calls_needed=0), dict(calls_needed=False), dict(calls_needed=-1),
                        dict(stage_retries_used=-1), dict(preapproved_extra_calls=0.25),
                        dict(auto_continuations_used=MAX_AUTO_CONTINUATIONS, max_auto_continuations=100)):
            with self.subTest(request=request):
                self.assertIsNone(continuation_decision(timeout, calls_remaining_in_allowance=1, **request).action)

    def test_replayed_answer_variants(self):
        replays = sd.REPLAYS
        empty = f"The writer proposed no file changes; see a.md. {replays}"
        # Zero-call recheck is autonomous
        recheck = Stop("BLOCKED", "IMPLEMENTATION", empty + sd.RECHECK)
        d = continuation_decision(recheck, calls_needed=0)
        self.assertEqual((d.category, d.action), ("autonomous", "recheck_candidate"))
        # Single retry within allowance is autonomous
        writer = Stop("BLOCKED", "TEST_IMPLEMENTATION", empty)
        d = continuation_decision(writer, calls_remaining_in_allowance=1)
        self.assertEqual((d.category, d.action), ("autonomous", "retry_agent_once"))
        # Retry needing preapproved budget
        d = continuation_decision(writer, calls_remaining_in_allowance=0, preapproved_extra_calls=1)
        self.assertEqual((d.category, d.action), ("preapproved_budget", "retry_agent_with_preapproved_calls"))
        # Retry exceeding ceiling
        d = continuation_decision(writer, calls_remaining_in_allowance=0, preapproved_extra_calls=0)
        self.assertEqual((d.category, d.condition), ("owner_required", "call_ceiling_exceeded"))
        # Second retry for same stage is always refused
        d = continuation_decision(writer, calls_remaining_in_allowance=5, stage_retries_used=1)
        self.assertEqual((d.category, d.condition), ("owner_required", "retry_already_used_for_stage"))
        # Refinement replay
        ref = Stop("BLOCKED", "REFINING", f"bad. {replays}")
        self.assertEqual(continuation_decision(ref, calls_remaining_in_allowance=1).action, "retry_agent_once")
        # Refused again replay
        again = f"No progress: same.{sd.ASKS_ANEW}./verrun resume F001 --retry-agent{sd.ASKS_ANEW_END}tasks/F001.md"
        d = continuation_decision(Stop("BLOCKED", "IMPLEMENTATION", again, "F001"), calls_remaining_in_allowance=1)
        self.assertEqual((d.category, d.action), ("autonomous", "retry_agent_once"))
        # Approved test lines conflict ALWAYS requires owner
        wrong = (f"{sd.WRONG_LINES}x): ./verrun approve F001 --baseline, or "
                 f"./verrun resume F001 --retry-agent{sd.WRONG_LINES_END}")
        d = continuation_decision(
            Stop("BLOCKED", "IMPLEMENTATION", wrong, "F001"),
            calls_remaining_in_allowance=5,
            preapproved_extra_calls=5,
        )
        self.assertEqual((d.category, d.condition), ("owner_required", "approved_lines_conflict"))

    def test_call_limit_pause_only_uses_preapproved_budget(self):
        stop = Stop("PAUSED", resume_stage="IMPLEMENTATION", budget=object(), requires_limit=True)
        d_ok = continuation_decision(stop, calls_needed=2, preapproved_extra_calls=3)
        self.assertEqual((d_ok.category, d_ok.action), ("preapproved_budget", "consume_preapproved_calls"))
        d_over = continuation_decision(stop, calls_needed=4, preapproved_extra_calls=3)
        self.assertEqual((d_over.category, d_over.condition), ("owner_required", "call_ceiling_exceeded"))
        d_none = continuation_decision(stop, calls_needed=None, preapproved_extra_calls=10)
        self.assertEqual((d_none.category, d_none.condition), ("owner_required", "call_ceiling_exceeded"))

    def test_failed_timeout_vs_process_error_and_unclassified_blocked(self):
        to = Stop("FAILED", resume_stage="IMPLEMENTATION", reason="Model call failed: timeout")
        self.assertEqual(continuation_decision(to, calls_remaining_in_allowance=1).action, "retry_after_timeout")
        self.assertEqual(
            continuation_decision(to, calls_remaining_in_allowance=0, preapproved_extra_calls=1).category,
            "preapproved_budget",
        )
        self.assertEqual(
            continuation_decision(to, calls_remaining_in_allowance=1, stage_retries_used=1).condition,
            "retry_already_used_for_stage",
        )
        pe = Stop("FAILED", resume_stage="IMPLEMENTATION", reason="Model call failed: process_error")
        self.assertEqual(continuation_decision(pe, calls_remaining_in_allowance=5).category, "owner_required")
        for note in ("codex: authentication", "outside the approved scope", "CHECK also fails without this task's changes:"):
            self.assertEqual(
                continuation_decision(Stop("BLOCKED", "IMPLEMENTATION", note), calls_remaining_in_allowance=5).category,
                "owner_required",
            )


if __name__ == "__main__":
    unittest.main()
