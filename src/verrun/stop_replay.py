"""Read-only offline stop replay and anonymized aggregate reconciliation.

Never executes workflow actions, switches providers, raises limits, renews approvals, touches
network/provider CLIs, or reads private pilot logs. Writes output only when an explicit CLI
--output path is supplied.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from .task_views import stop_decisions as sd
from .task_views.stop_decisions import Stop, replay_scenarios


def run_replay(scenarios):
    """Run deterministic replay over copied scenario inputs with stable ordering by name."""
    frozen = deepcopy(list(scenarios))
    ordered = sorted(frozen, key=lambda item: item["name"])
    raw_results = replay_scenarios(ordered)
    results = []
    for entry, row in zip(ordered, raw_results):
        results.append({
            **row,
            "group": entry.get("group", "other"),
            "synthetic": bool(entry.get("synthetic", False)),
            "data_quality": entry.get("data_quality", "synthetic" if entry.get("synthetic") else "recorded"),
        })
    counts = {}
    for row in results:
        counts[row["category"]] = counts.get(row["category"], 0) + 1
    return {
        "schema_version": 1,
        "count": len(results),
        "categories": dict(sorted(counts.items())),
        "results": results,
    }


def reconcile_aggregates(replay_agg, deepdive_agg):
    """Reconcile the 109 historical stop events, 102 unique transitions and 7 self-transitions."""
    strict = replay_agg["all_109_events_strict_actual_quota"]
    optimistic = replay_agg["all_109_events_optimistic_quota_known"]
    dedup = replay_agg["dedup_102_events_optimistic_quota_known"]
    breakdown = deepdive_agg["stop_events_breakdown"]
    to_status = breakdown["events_to_status"]
    self_transitions = sum(breakdown["self_transitions_from_eq_to"].values())
    all_events = breakdown["blocked_paused_all_incl_self"]
    unique_transitions = breakdown["blocked_paused_from_ne_to"]
    reasons = breakdown["reasons_blocked_paused_incl_self"]
    budget_extra = reasons.get("extra_calls", 0)
    budget_limit = reasons.get("model_call_limit", 0)
    if all_events != unique_transitions + self_transitions:
        raise ValueError("Aggregate transition counts do not reconcile")
    return {
        "schema_version": 1,
        "totals": {
            "all_events": all_events,
            "unique_transitions": unique_transitions,
            "self_transitions": self_transitions,
            "by_status": dict(sorted(to_status.items())),
            "failed_events": max(0, all_events - sum(to_status.values())),
        },
        "strict_autonomous": strict["categories"]["autonomous"],
        "conditional_autonomous": optimistic["categories"]["autonomous"],
        "budget_candidates": budget_extra + budget_limit,
        "budget_split": {"extra_calls": budget_extra, "model_call_limit": budget_limit},
        "strict_breakdown": dict(sorted(strict["categories"].items())),
        "conditional_109_breakdown": dict(sorted(optimistic["categories"].items())),
        "conditional_102_breakdown": dict(sorted(dedup["categories"].items())),
        "writer_no_changes_with_marker": replay_agg["writer_no_changes_with_replays_marker"],
        "quota_events_with_resets_at_in_runs": replay_agg["quota_events_with_reported_resets_at"],
        "missing_per_event_fields": [
            "event_level_replay_kind",
            "event_bound_quota_resets_at",
            "calls_remaining_in_allowance",
            "stage_retries_used",
            "auto_continuations_used",
            "calls_needed_vs_preapproved_extra_calls",
            "failure_origin",
            "unknown_outcome",
        ],
        "estimate_62_valid_target": False,
        "estimate_62_reason": (
            "baseline_changed (11 events: 4 unique, 7 self-transitions) always requires an owner decision"
        ),
        "documented_saved_model_calls": None,
    }


def synthetic_benchmark_scenarios(fixed_now):
    """Explicitly synthetic replay set covering 4 writer candidates, 7 quota cases and safety guards."""
    empty = f"The writer proposed no file changes; see report.md. {sd.REPLAYS}"
    scenarios = [
        # 4 synthetic writer_no_changes candidates (event-level raw logs absent -> marked synthetic=True).
        {
            "name": "writer_01_test_within_allowance",
            "group": "writer_no_changes",
            "synthetic": True,
            "stop": Stop("BLOCKED", "TEST_IMPLEMENTATION", empty),
            "options": {"calls_remaining_in_allowance": 1},
        },
        {
            "name": "writer_02_impl_zero_call_recheck",
            "group": "writer_no_changes",
            "synthetic": True,
            "stop": Stop("BLOCKED", "IMPLEMENTATION", empty + sd.RECHECK),
            "options": {"calls_needed": 0},
        },
        {
            "name": "writer_03_impl_retry_once_preapproved",
            "group": "writer_no_changes",
            "synthetic": True,
            "stop": Stop("BLOCKED", "IMPLEMENTATION", empty),
            "options": {"calls_remaining_in_allowance": 0, "preapproved_extra_calls": 1},
        },
        {
            "name": "writer_04_impl_retry_already_used",
            "group": "writer_no_changes",
            "synthetic": True,
            "stop": Stop("BLOCKED", "IMPLEMENTATION", empty),
            "options": {"calls_remaining_in_allowance": 2, "stage_retries_used": 1},
        },
    ]
    # 7 synthetic quota cases (exact event-bound resets_at missing in historical aggregates -> synthetic=True).
    quota_cases = (
        ("quota_01_before_reset", 300, False, True),
        ("quota_02_at_reset", 0, False, True),
        ("quota_03_after_reset", -300, False, True),
        ("quota_04_no_reset_cross_provider", None, False, True),
        ("quota_05_no_reset_session_with_other", None, False, False),
        ("quota_06_after_reset_no_allowance", -60, True, True),
        ("quota_07_before_reset_active_sibling", 120, False, True),
    )
    for name, delta, no_allowance, cross in quota_cases:
        latest = {"codex": {"status": "rejected", "observed_at": "2026-12-26T11:55:00Z"}}
        if delta is not None:
            latest["codex"]["resets_at"] = fixed_now + delta
        scenarios.append({
            "name": name,
            "group": "quota",
            "synthetic": True,
            "active_run": name.endswith("active_sibling"),
            "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
            "quota_context": {
                "providers": {"codex": {}},
                "latest": latest,
                "spent": {"provider": "codex", "finished_at": "2026-12-26T11:55:00Z"},
                "now": fixed_now,
            },
            "options": {
                "calls_remaining_in_allowance": 0 if no_allowance else 1,
                "cross_provider_required": cross,
                "consented_other_providers": ("claude",) if not cross else (),
            },
        })
    # Negative safety guards: MUST always yield owner_required / action=None.
    scenarios.extend([
        {
            "name": "guard_01_m6_unknown_outcome",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("PAUSED", "IMPLEMENTATION", "Interrupted"),
            "task_data": {"runs": [{"stage": "implement", "unfinished": True}]},
            "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
        },
        {
            "name": "guard_02_baseline_drift",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("BLOCKED", "IMPLEMENTATION", "Identity drift", drift=True),
            "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
        },
        {
            "name": "guard_03_build_timeout",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("FAILED", "GREEN_VERIFICATION", "UNITTEST: timeout"),
            "task_data": {"runs": []},
            "check_names": ("UNITTEST",),
            "options": {"calls_remaining_in_allowance": 5},
        },
        {
            "name": "guard_04_active_sibling_run",
            "group": "safety_guard",
            "synthetic": True,
            "active_run": True,
            "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
            "options": {"quota_state": "lifted", "calls_remaining_in_allowance": 5},
        },
        {
            "name": "guard_05_declined_extra_call_group",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("PAUSED", "FINAL_REVIEW", "Waiting for your yes to 2 model calls beyond the 3 approved"),
            "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5, "calls_needed": 2},
        },
        {
            "name": "guard_06_stale_refused_batch",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("PAUSED", "FINAL_REVIEW", "Model call limit reached: 8 of 9 used",
                         budget=True, requires_limit=True),
            "task_data": {"refused_batch": {"stage": "FINAL_REVIEW", "candidate": "old", "calls": 2},
                          "candidate_hash": "new"},
            "options": {"calls_needed": 2, "preapproved_extra_calls": 5},
        },
        {
            "name": "guard_07_unreadable_call_record",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("PAUSED", "IMPLEMENTATION", "Interrupted"),
            "task_data": {"runs": [{"stage": "implement", "unfinished": True,
                                    "failure": "The saved model call record could not be read"}]},
            "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
        },
        {
            "name": "guard_08_parallel_mixed_failure",
            "group": "safety_guard",
            "synthetic": True,
            "stop": Stop("BLOCKED", "PLAN_REVIEW", "Independent reviews failed: architect: a; tester: b"),
            "options": {"calls_remaining_in_allowance": 5},
        },
    ])
    return scenarios


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only offline stop replay and aggregate reconciliation.")
    parser.add_argument("--now", type=int, default=1_798_286_400, help="Explicit integer Unix clock for replay.")
    parser.add_argument("--replay-aggregate", type=Path, help="Path to anonymized e_replay_results.json.")
    parser.add_argument("--deepdive-aggregate", type=Path, help="Path to anonymized a4_deepdive.json.")
    parser.add_argument("--output", type=Path, help="Explicit destination JSON file for anonymized measurements.")
    args = parser.parse_args(argv)
    inputs = (args.replay_aggregate, args.deepdive_aggregate)
    if any(inputs) and not all(inputs):
        parser.error("--replay-aggregate and --deepdive-aggregate must be supplied together")
    if all(inputs) and args.output is not None and args.output.exists():
        if any(args.output.samefile(source) for source in inputs):
            parser.error("--output must be different from both aggregate inputs")
    payload = {"replay": run_replay(synthetic_benchmark_scenarios(args.now))}
    if all(inputs):
        payload["reconciliation"] = reconcile_aggregates(
            json.loads(args.replay_aggregate.read_text(encoding="utf-8")),
            json.loads(args.deepdive_aggregate.read_text(encoding="utf-8")),
        )
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
