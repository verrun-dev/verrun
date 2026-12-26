"""Pure tests for stop_decisions.continuation_decision, S1/M6 guards, and deterministic replay."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))

from verrun import views
from verrun.task_views import stop_decisions as sd
from verrun.task_views.stop_decisions import (
    Continuation,
    MAX_AUTO_CONTINUATIONS,
    Stop,
    continuation_decision,
    replay_scenarios,
    timeout_origin,
    unclarified_unknown_outcome,
)

FIXED_NOW = 1_798_286_400  # 2026-12-26T12:00:00Z


class StopAutonomyDecisionTest(unittest.TestCase):
    def test_replay_cannot_discard_crashes_when_other_task_data_is_missing(self):
        scenario = {
            "name": "reset", "stop": Stop("BLOCKED", reason="codex: quota"),
            "options": {"quota_state": "lifted", "calls_remaining_in_allowance": 1},
        }
        self.assertEqual(replay_scenarios([scenario])[0]["action"], "resume_after_quota")
        for evidence in ({"crashes": [("implement-1", "implement")]},
                         {"task_data": {"runs": [{"unfinished": True}]}}):
            with self.subTest(evidence=evidence):
                result, = replay_scenarios([{**scenario, **evidence}])
                self.assertTrue(result["unknown_outcome"])
                self.assertEqual(result["condition"], "unknown_outcome_requires_owner")
                self.assertIsNone(result["action"])

    def test_provider_timeout_requires_matching_provider_slot_and_failure(self):
        reason = "CODEX/developer: timeout"
        run = {"stage": "implement", "provider": "codex", "slot": "developer",
               "failure_kind": "timeout", "failure": reason}

        def origin(note, **changes):
            return timeout_origin({"runs": [{**run, **changes}]}, stage="FAILED",
                                  resume_stage="IMPLEMENTATION", reason=note,
                                  providers=("codex", "gemini", "local"))

        self.assertEqual(origin(reason), "provider")
        self.assertEqual(origin("local: timeout", provider="local", failure="local: timeout"), "provider")
        self.assertEqual(origin(reason, provider="gemini"), "unknown")
        self.assertEqual(origin(reason, slot="architect"), "unknown")
        self.assertEqual(origin(reason, failure="GEMINI/developer: timeout"), "unknown")
        self.assertEqual(origin("Unrelated: " + reason), "unknown")
        self.assertEqual(origin("Independent reviews failed: developer, tester: " + reason), "unknown")
        self.assertEqual(timeout_origin({"runs": [run]}, stage="FAILED", resume_stage="IMPLEMENTATION",
                                        reason=reason, unknown_outcome=True), "unknown")

    def test_replay_rechecks_supplied_provider_hint_against_task_evidence(self):
        scenario = {
            "name": "conflicting", "stop": Stop("FAILED", "IMPLEMENTATION", "CODEX/developer: timeout",
                                                failure_origin="provider"),
            "task_data": {"runs": []}, "options": {"calls_remaining_in_allowance": 1},
        }
        result, = replay_scenarios([scenario])
        self.assertEqual((result["failure_origin"], result["category"]), ("unknown", "owner_required"))

    def test_parallel_review_timeout_needs_allowance_for_all_failed_reviewers(self):
        stop = Stop("FAILED", "PLAN_REVIEW",
                    "Independent reviews failed: architect, tester: CLAUDE/architect: timeout",
                    failure_origin="provider")
        for estimate in (None, 1, 2):
            decision = continuation_decision(stop, calls_remaining_in_allowance=1, calls_needed=estimate)
            self.assertEqual((decision.category, decision.action), ("owner_required", None))
        self.assertEqual(continuation_decision(stop, calls_remaining_in_allowance=2).action,
                         "retry_after_timeout")
        self.assertIsNone(continuation_decision(stop, calls_remaining_in_allowance=2, calls_needed=3).action)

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
            (Stop("BLOCKED", unknown_outcome=True, reason="codex: quota"), "unknown_outcome_requires_owner"),
            (Stop("FAILED", "IMPLEMENTATION", "CODEX/developer: timeout",
                  failure_origin="provider", unknown_outcome=True), "unknown_outcome_requires_owner"),
            (Stop("PAUSED", "IMPLEMENTATION",
                  f"{sd.UNKNOWN_OUTCOME_PREFIX} implement (implement-developer-1)"),
             "unknown_outcome_requires_owner"),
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
        timeout = Stop("FAILED", "IMPLEMENTATION", "GEMINI/developer: timeout", failure_origin="provider")
        for request in (dict(calls_needed=0), dict(calls_needed=False), dict(calls_needed=-1),
                        dict(stage_retries_used=-1), dict(preapproved_extra_calls=0.25),
                        dict(auto_continuations_used=MAX_AUTO_CONTINUATIONS, max_auto_continuations=100)):
            with self.subTest(request=request):
                self.assertIsNone(continuation_decision(timeout, calls_remaining_in_allowance=1, **request).action)

    def test_replayed_answer_variants(self):
        replays = sd.REPLAYS
        empty = f"The writer proposed no file changes; its reasons are in a.md. {replays}"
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

    def test_s1_timeout_requires_structured_provider_origin_and_blocks_build_and_unidentified(self):
        # Unidentified bare strings ending in "timeout" must NOT propose an automatic retry.
        for reason, resume_stage in (
            ("codex: timeout", "IMPLEMENTATION"),
            ("gemini: timeout", None),
            ("Model call failed: timeout", "IMPLEMENTATION"),
            ("timeout", "IMPLEMENTATION"),
            ("CODEX/developer: timeout", "IMPLEMENTATION"),
        ):
            with self.subTest(bare=reason, resume_stage=resume_stage):
                d = continuation_decision(
                    Stop("FAILED", resume_stage=resume_stage, reason=reason),
                    calls_remaining_in_allowance=5,
                    preapproved_extra_calls=5,
                )
                self.assertEqual((d.category, d.action, d.condition),
                                 ("owner_required", None, "unidentified_timeout_requires_owner"))

        # Build timeouts always stop for the owner, even if caller passes failure_origin="provider".
        for reason, resume_stage, origin in (
            ("GREEN: timeout", "GREEN_VERIFICATION", "build"),
            ("GREEN: timeout", "IMPLEMENTATION", "build"),
            ("UNITTEST: timeout", "GREEN_VERIFICATION", "provider"),
            ("MAVEN-JAVA-21: timeout", "GREEN_VERIFICATION", None),
            ("RED: timeout", "RED_VERIFICATION", "build"),
        ):
            with self.subTest(build=reason, resume_stage=resume_stage, origin=origin):
                d = continuation_decision(
                    Stop("FAILED", resume_stage=resume_stage, reason=reason, failure_origin=origin),
                    calls_remaining_in_allowance=5,
                    preapproved_extra_calls=5,
                )
                self.assertEqual((d.category, d.action, d.condition),
                                 ("owner_required", None, "build_timeout_requires_owner"))

        # Unambiguous provider timeout advises at most one retry within explicit remaining allowance.
        prov_to = Stop("FAILED", resume_stage="IMPLEMENTATION",
                       reason="CODEX/developer: timeout", failure_origin="provider")
        self.assertEqual(
            continuation_decision(prov_to, calls_remaining_in_allowance=1).action,
            "retry_after_timeout",
        )
        self.assertEqual(
            continuation_decision(prov_to, calls_remaining_in_allowance=0, preapproved_extra_calls=1).category,
            "preapproved_budget",
        )
        self.assertEqual(
            continuation_decision(prov_to, calls_remaining_in_allowance=0, preapproved_extra_calls=0).condition,
            "call_ceiling_exceeded",
        )
        self.assertEqual(
            continuation_decision(prov_to, calls_remaining_in_allowance=1, stage_retries_used=1).condition,
            "retry_already_used_for_stage",
        )

        # Other process failures and unclassified BLOCKED stops stay owner_required.
        pe = Stop("FAILED", resume_stage="IMPLEMENTATION", reason="Model call failed: process_error")
        self.assertEqual(continuation_decision(pe, calls_remaining_in_allowance=5).category, "owner_required")
        for note in ("codex: authentication", "outside the approved scope", "CHECK also fails without this task's changes:"):
            self.assertEqual(
                continuation_decision(Stop("BLOCKED", "IMPLEMENTATION", note), calls_remaining_in_allowance=5).category,
                "owner_required",
            )

    def test_timeout_origin_and_unknown_outcome_extractors_and_stop_facts(self):
        provider_run = {
            "stage": "implement",
            "provider": "codex",
            "failure_kind": "timeout",
            "failure": "CODEX/developer: timeout",
            "artifact_directory": "implement-developer-1",
        }
        self.assertEqual(
            timeout_origin({"runs": [provider_run]}, stage="FAILED", resume_stage="IMPLEMENTATION",
                           reason="CODEX/developer: timeout", providers=("codex", "gemini"),
                           check_names=("UNITTEST",)),
            "provider",
        )
        # Parallel review wrapper prefix matches too.
        review_run = {
            "stage": "review",
            "provider": "claude",
            "failure_kind": "timeout",
            "failure": "CLAUDE/architect: timeout",
        }
        self.assertEqual(
            timeout_origin({"runs": [review_run]}, stage="FAILED", resume_stage="PLAN_REVIEW",
                           reason="Independent reviews failed: architect, tester: CLAUDE/architect: timeout",
                           providers=("claude", "gemini")),
            "provider",
        )
        # Build check name or DIFF-/RED/BASELINE suffix classifies as build even with a previous provider run.
        for label in ("GREEN", "RED", "UNITTEST", "MAVEN-JAVA-21", "DIFF-1", "UNITTEST-BASELINE", "NPM-INSTALL-OTHER"):
            with self.subTest(label=label):
                self.assertEqual(
                    timeout_origin({"runs": [provider_run]}, stage="FAILED", resume_stage="IMPLEMENTATION",
                                   reason=f"{label}: timeout", providers=("codex",),
                                   check_names=("UNITTEST", "MAVEN-JAVA-21")),
                    "build",
                )
        # Missing run evidence, wrong stage, unfinished run, or unknown provider => unknown.
        self.assertEqual(
            timeout_origin({"runs": []}, stage="FAILED", resume_stage="IMPLEMENTATION",
                           reason="CODEX/developer: timeout", providers=("codex",)),
            "unknown",
        )
        self.assertEqual(
            timeout_origin({"runs": [{**provider_run, "unfinished": True}]}, stage="FAILED",
                           resume_stage="IMPLEMENTATION", reason="CODEX/developer: timeout", providers=("codex",)),
            "unknown",
        )
        self.assertEqual(
            timeout_origin({"runs": [{**provider_run, "stage": "plan"}]}, stage="FAILED",
                           resume_stage="IMPLEMENTATION", reason="CODEX/developer: timeout", providers=("codex",)),
            "unknown",
        )
        self.assertEqual(
            timeout_origin({"runs": [{**provider_run, "provider": "other"}]}, stage="FAILED",
                           resume_stage="IMPLEMENTATION", reason="CODEX/developer: timeout", providers=("codex",)),
            "unknown",
        )
        self.assertTrue(
            unclarified_unknown_outcome({"runs": [{"unfinished": True, "artifact_directory": "plan-1"}]})
        )
        self.assertFalse(
            unclarified_unknown_outcome({
                "runs": [{"unfinished": True, "artifact_directory": "plan-1"}],
                "clarified_unfinished": ["plan-1"],
            })
        )
        # End-to-end through views.StopFacts.
        flow = SimpleNamespace(
            task={"id": "F001"},
            cfg={"providers": {"codex": {}}, "quality": {"checks": [{"name": "UNITTEST"}]}},
            state=SimpleNamespace(directory="not-a-path"),
        )
        data = {
            "stage": "FAILED",
            "resume_stage": "IMPLEMENTATION",
            "events": [{"from": "IMPLEMENTATION", "to": "FAILED", "note": "CODEX/developer: timeout"}],
            "runs": [provider_run],
        }
        facts = views.StopFacts(data, flow=flow)
        self.assertEqual((facts.failure_origin, facts.unknown_outcome), ("provider", False))
        self.assertEqual(continuation_decision(facts, calls_remaining_in_allowance=1).action, "retry_after_timeout")

        data_build = {
            "stage": "FAILED",
            "resume_stage": "GREEN_VERIFICATION",
            "events": [{"from": "GREEN_VERIFICATION", "to": "FAILED", "note": "UNITTEST: timeout"}],
            "runs": [provider_run],
        }
        build_facts = views.StopFacts(data_build, flow=flow)
        self.assertEqual((build_facts.failure_origin, build_facts.unknown_outcome), ("build", False))
        self.assertEqual(
            continuation_decision(build_facts, calls_remaining_in_allowance=5).condition,
            "build_timeout_requires_owner",
        )

    def test_deterministic_replay_matrix_runs_twice_identically(self):
        replays = sd.REPLAYS
        empty = f"The writer proposed no file changes; see a.md. {replays}"
        wrong = (f"{sd.WRONG_LINES}x): ./verrun approve F001 --baseline, or "
                 f"./verrun resume F001 --retry-agent{sd.WRONG_LINES_END}")
        again = f"No progress: same.{sd.ASKS_ANEW}./verrun resume F001 --retry-agent{sd.ASKS_ANEW_END}tasks/F001.md"
        scenarios = [
            {
                "name": "quota_before_reset",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
                "quota_context": {
                    "providers": {"codex": {}},
                    "latest": {"codex": {"status": "rejected", "resets_at": FIXED_NOW + 600, "observed_at": "2026-12-26T11:55:00Z"}},
                    "spent": {"provider": "codex", "finished_at": "2026-12-26T11:55:00Z"},
                    "now": FIXED_NOW,
                },
                "options": {"calls_remaining_in_allowance": 1},
            },
            {
                "name": "quota_after_reset",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
                "quota_context": {
                    "providers": {"codex": {}},
                    "latest": {"codex": {"status": "rejected", "resets_at": FIXED_NOW, "observed_at": "2026-12-26T11:55:00Z"}},
                    "spent": {"provider": "codex", "finished_at": "2026-12-26T11:55:00Z"},
                    "now": FIXED_NOW,
                },
                "options": {"calls_remaining_in_allowance": 1},
            },
            {
                "name": "quota_switch_session_vs_cross",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
                "options": {"quota_state": "wait", "consented_other_providers": ("claude",),
                            "cross_provider_required": False, "calls_remaining_in_allowance": 1},
            },
            {
                "name": "separate_budget_approval_within_ceiling",
                "stop": Stop("PAUSED", "IMPLEMENTATION", "Model call limit reached: 6 of 6 used",
                             budget=True, requires_limit=True),
                "options": {"calls_needed": 2, "preapproved_extra_calls": 4},
            },
            {
                "name": "cap_correction_limit",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", "Correction limit reached", limit="correction"),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "cap_plan_revision_limit",
                "stop": Stop("BLOCKED", "CHANGES_REQUIRED", "Plan revision limit reached", limit="plan"),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "cap_auto_continuations",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
                "options": {"quota_state": "lifted", "calls_remaining_in_allowance": 5,
                            "auto_continuations_used": MAX_AUTO_CONTINUATIONS},
            },
            {
                "name": "new_baseline_source_drift",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", "Identity drift", drift=True),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "changed_policy_drift",
                "stop": Stop("BLOCKED", "PLAN_REVIEW", "Policy hash changed", drift=True),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "owner_pause",
                "stop": Stop("PAUSED", "IMPLEMENTATION", "Interrupted by owner; saved checkpoint"),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "owner_cancel",
                "stop": Stop("CANCELLED", "IMPLEMENTATION", "Requested from terminal"),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "refused_writer_replay_once",
                "stop": Stop("BLOCKED", "TEST_IMPLEMENTATION", empty),
                "options": {"calls_remaining_in_allowance": 1},
            },
            {
                "name": "refused_writer_recheck_zero_call",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", empty + sd.RECHECK),
                "options": {"calls_needed": 0},
            },
            {
                "name": "refused_again_replay",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", again, "F001"),
                "options": {"calls_remaining_in_allowance": 1},
            },
            {
                "name": "refused_approved_lines_conflict",
                "stop": Stop("BLOCKED", "IMPLEMENTATION", wrong, "F001"),
                "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
            },
            {
                "name": "parallel_review_mixed_failure",
                "stop": Stop("BLOCKED", "PLAN_REVIEW", "Independent reviews failed: architect: x; tester: y"),
                "options": {"calls_remaining_in_allowance": 5},
            },
            {
                "name": "parallel_review_confirmed_provider_timeout",
                "stop": Stop("FAILED", "PLAN_REVIEW", "Independent reviews failed: architect, tester: CLAUDE/architect: timeout"),
                "task_data": {"runs": [{"stage": "review", "provider": "claude", "failure_kind": "timeout",
                                        "failure": "CLAUDE/architect: timeout"}]},
                "providers": ("claude", "gemini"),
                "options": {"calls_remaining_in_allowance": 2},
            },
            {
                "name": "build_timeout_green",
                "stop": Stop("FAILED", "GREEN_VERIFICATION", "UNITTEST: timeout"),
                "task_data": {"runs": [{"stage": "implement", "provider": "codex", "failure_kind": "timeout",
                                        "failure": "CODEX/developer: timeout"}]},
                "providers": ("codex",),
                "check_names": ("UNITTEST",),
                "options": {"calls_remaining_in_allowance": 5},
            },
            {
                "name": "unidentified_timeout_bare_string",
                "stop": Stop("FAILED", "IMPLEMENTATION", "timeout"),
                "task_data": {"runs": []},
                "options": {"calls_remaining_in_allowance": 5},
            },
            {
                "name": "unknown_outcome_unclarified",
                "stop": Stop("PAUSED", "IMPLEMENTATION", "Interrupted"),
                "task_data": {"runs": [{"stage": "implement", "unfinished": True,
                                        "artifact_directory": "implement-developer-1"}]},
                "options": {"calls_remaining_in_allowance": 5},
            },
            {
                "name": "unknown_outcome_clarified_owner_pause_stays_owner",
                "stop": Stop("PAUSED", "IMPLEMENTATION", "Interrupted by owner; saved checkpoint"),
                "task_data": {"runs": [{"stage": "implement", "unfinished": True,
                                        "artifact_directory": "implement-developer-1"}],
                              "clarified_unfinished": ["implement-developer-1"]},
                "options": {"calls_remaining_in_allowance": 5},
            },
        ]
        snapshot = deepcopy(scenarios)
        first = replay_scenarios(scenarios)
        second = replay_scenarios(scenarios)
        self.assertEqual(first, second)
        self.assertEqual(scenarios, snapshot)
        by_name = {row["name"]: row for row in first}
        self.assertEqual((by_name["quota_before_reset"]["quota_state"], by_name["quota_before_reset"]["action"]),
                         ("wait_until", "wait_for_quota"))
        self.assertEqual((by_name["quota_after_reset"]["quota_state"], by_name["quota_after_reset"]["action"]),
                         ("lifted", "resume_after_quota"))
        self.assertEqual(by_name["build_timeout_green"]["condition"], "build_timeout_requires_owner")
        self.assertEqual(by_name["unidentified_timeout_bare_string"]["condition"], "unidentified_timeout_requires_owner")
        self.assertEqual(by_name["unknown_outcome_unclarified"]["condition"], "unknown_outcome_requires_owner")
        self.assertEqual(by_name["parallel_review_confirmed_provider_timeout"]["action"], "retry_after_timeout")
        self.assertEqual(by_name["parallel_review_mixed_failure"]["category"], "owner_required")
        self.assertEqual(by_name["separate_budget_approval_within_ceiling"]["category"], "preapproved_budget")

    def test_del3_boundary_regressions_on_stop_decisions(self):
        # M03: requires_limit takes precedence over approval in stop_code.
        self.assertEqual(sd.stop_code(Stop("PAUSED", approval="scope", requires_limit=True)), "call_limit")
        # M04 & M05: asks_again rejects dash-prefixed and multi-word launchers.
        for bad_launcher in ("-x", "env verrun", "verrun --flag"):
            note = f"No progress: same.{sd.ASKS_ANEW}{bad_launcher} resume F001 --retry-agent{sd.ASKS_ANEW_END}a.md"
            self.assertFalse(sd.asks_again(note, "F001", sd.ASKS_ANEW, sd.ASKS_ANEW_END), bad_launcher)
        # M07: WRONG_LINES without a valid retry-agent command for the task is NOT recognised.
        bad_wrong = (f"{sd.WRONG_LINES}x): ./verrun approve F001 --baseline, or "
                     f"./verrun resume F999 --retry-agent{sd.WRONG_LINES_END}")
        self.assertIsNone(sd.replayed_answer(Stop("BLOCKED", "IMPLEMENTATION", bad_wrong, "F001")))
        # M09: quota_returned treats exact reset == now as lifted.
        quota = {"status": "rejected", "resets_at": FIXED_NOW, "observed_at": "2"}
        self.assertTrue(sd.quota_returned(quota, "2", FIXED_NOW))
        self.assertFalse(sd.quota_returned(quota, "2", FIXED_NOW - 1))


if __name__ == "__main__":
    unittest.main()
