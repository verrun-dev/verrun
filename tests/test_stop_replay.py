"""Import-cycle break, stop_notes extraction, hardened replay edges, and stop_replay reconciliation."""
import ast
from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))

from verrun import metrics
from verrun.task_views import stop_decisions as sd
from verrun.task_views.stop_decisions import Stop, continuation_decision, replay_scenarios

FIXED_NOW = 1_798_286_400  # 2026-12-26T12:00:00Z


class ImportCycleBreakTest(unittest.TestCase):
    """Fresh-process import measurement for verrun.task_views.stop_decisions."""

    def test_stop_decisions_imports_without_metrics_or_entries_and_stays_under_15_modules(self):
        code = """import sys, json
before = set(sys.modules)
import verrun.task_views.stop_decisions
loaded = sorted(m for m in set(sys.modules) - before if m == "verrun" or m.startswith("verrun."))
print(json.dumps(loaded))
"""
        env = {
            "PYTHONPATH": str(SOURCE),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", ""),
        }
        loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], env=env, text=True))
        forbidden = ("verrun.metrics", "verrun.workflow", "verrun.views", "verrun.suggest", "verrun.main")
        for name in forbidden:
            self.assertNotIn(name, loaded, f"{name} must not be imported by stop_decisions")
        self.assertLessEqual(len(loaded), 15, f"loaded {len(loaded)} modules: {loaded}")

    def test_metrics_reexports_stop_notes_helpers_without_duplication(self):
        from verrun import stop_notes

        self.assertIs(metrics.exhausted, stop_notes.exhausted)
        self.assertIs(metrics.stop_reason, stop_notes.stop_reason)
        self.assertIs(metrics.STATIC_STOPS, stop_notes.STATIC_STOPS)
        self.assertIs(metrics.BASELINE_FAILED, stop_notes.BASELINE_FAILED)

    def test_stop_replay_stays_isolated_while_continuation_decision_wires_workflow(self):
        # Task 2 Deliverable 7: `continuation_decision` is the single shared decision rule for bounded
        # self-repair inside the workflow execution modules, while `stop_replay` remains strictly offline.
        allowed_for_continuation = {
            "workflow.py", "workflow_implementation.py", "workflow_verification.py",
            "workflow_reviews.py", "workflow_steps/refinement_retry.py",
        }
        for rel in ("workflow.py", "main.py", "cli_commands/automatic_run.py", "call_budget.py",
                    "workflow_implementation.py", "workflow_verification.py", "workflow_reviews.py",
                    "workflow_steps/refinement_retry.py"):
            text = (SOURCE / "verrun" / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names = {a.name for a in node.names}
                    if rel not in allowed_for_continuation:
                        self.assertNotIn("continuation_decision", names, rel)
                    self.assertNotIn("stop_replay", node.module or "", rel)
                    self.assertNotIn("stop_replay", names, rel)
                elif isinstance(node, ast.Import):
                    for a in node.names:
                        self.assertNotEqual(a.name, "verrun.stop_replay", rel)
        self.assertIn("continuation_decision", (SOURCE / "verrun/workflow.py").read_text(encoding="utf-8"))


class StopReplayEdgesTest(unittest.TestCase):
    """Edge-case guards around active runs, declined groups, unreadable records, and quota boundaries."""

    def test_active_sibling_or_working_run_always_requires_owner(self):
        stop = Stop("BLOCKED", "IMPLEMENTATION", "codex: quota", active_run=True)
        decision = continuation_decision(
            stop,
            quota_state="lifted",
            calls_remaining_in_allowance=5,
            preapproved_extra_calls=5,
        )
        self.assertEqual((decision.category, decision.action, decision.condition),
                         ("owner_required", None, "active_run_in_progress"))

    def test_declined_extra_call_group_without_preapproved_budget_requires_owner(self):
        stop = Stop("PAUSED", "FINAL_REVIEW", "Waiting for your yes to 2 model calls beyond the 3 approved")
        decision = continuation_decision(
            stop,
            calls_remaining_in_allowance=5,
            preapproved_extra_calls=5,
            calls_needed=2,
        )
        self.assertEqual((decision.category, decision.action, decision.condition),
                         ("owner_required", None, "extra_calls_declined_requires_owner"))

    def test_unreadable_call_record_without_artifact_blocks_as_unknown_outcome(self):
        scenario = {
            "name": "unreadable_call",
            "stop": Stop("PAUSED", "IMPLEMENTATION", "Interrupted"),
            "task_data": {"runs": [{
                "stage": "implement",
                "unfinished": True,
                "failure_kind": "interrupted",
                "failure": "The saved model call record could not be read",
            }]},
            "options": {"calls_remaining_in_allowance": 5, "preapproved_extra_calls": 5},
        }
        result, = replay_scenarios([scenario])
        self.assertTrue(result["unknown_outcome"])
        self.assertEqual((result["category"], result["action"], result["condition"]),
                         ("owner_required", None, "unknown_outcome_requires_owner"))

    def test_quota_reset_exact_boundaries_before_at_and_after(self):
        for delta, expected_state, expected_action in (
            (1, "wait_until", "wait_for_quota"),
            (0, "lifted", "resume_after_quota"),
            (-1, "lifted", "resume_after_quota"),
        ):
            with self.subTest(delta=delta):
                scenario = {
                    "name": f"quota_{delta}",
                    "stop": Stop("BLOCKED", "IMPLEMENTATION", "codex: quota"),
                    "quota_context": {
                        "providers": {"codex": {}},
                        "latest": {"codex": {
                            "status": "rejected",
                            "resets_at": FIXED_NOW + delta,
                            "observed_at": "2026-12-26T11:55:00Z",
                        }},
                        "spent": {"provider": "codex", "finished_at": "2026-12-26T11:55:00Z"},
                        "now": FIXED_NOW,
                    },
                    "options": {"calls_remaining_in_allowance": 1},
                }
                result, = replay_scenarios([scenario])
                self.assertEqual((result["quota_state"], result["action"]), (expected_state, expected_action))

    def test_stale_refused_batch_candidate_requires_owner(self):
        scenario = {
            "name": "stale_refused_batch",
            "stop": Stop("PAUSED", "FINAL_REVIEW", "Model call limit reached: 8 of 9 used",
                         budget=True, requires_limit=True),
            "task_data": {
                "refused_batch": {"stage": "FINAL_REVIEW", "candidate": "old-cand", "calls": 2},
                "candidate_hash": "new-cand",
            },
            "options": {"calls_needed": 2, "preapproved_extra_calls": 5},
        }
        result, = replay_scenarios([scenario])
        self.assertEqual((result["category"], result["action"], result["condition"]),
                         ("owner_required", None, "stale_refused_batch_requires_owner"))

    def test_quota_option_cannot_override_a_future_reset(self):
        from verrun import stop_replay

        scenario = next(s for s in stop_replay.synthetic_benchmark_scenarios(FIXED_NOW)
                        if s["name"] == "quota_01_before_reset")
        scenario["options"]["quota_state"] = "lifted"
        with self.assertRaisesRegex(ValueError, "quota_state"):
            replay_scenarios([scenario])
        scenario["options"]["quota_state"] = "wait_until"
        result, = replay_scenarios([scenario])
        self.assertEqual(result["action"], "wait_for_quota")


class StopReplayModuleTest(unittest.TestCase):
    """Dedicated read-only replay and aggregate reconciliation boundary."""

    def test_cli_refuses_an_unpaired_aggregate_before_writing(self):
        from verrun import stop_replay

        with TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            source.write_text("{}", encoding="utf-8")
            output = Path(directory) / "out.json"
            for flag in ("--replay-aggregate", "--deepdive-aggregate"):
                with self.subTest(flag=flag), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit) as error:
                        stop_replay.main([flag, str(source), "--output", str(output)])
                    self.assertEqual(error.exception.code, 2)
                    self.assertFalse(output.exists())

    def test_cli_refuses_output_aliases_of_either_aggregate_before_processing(self):
        from verrun import stop_replay

        with TemporaryDirectory() as directory:
            replay = Path(directory) / "replay.json"
            deepdive = Path(directory) / "deepdive.json"
            for source in (replay, deepdive):
                source.write_text("{}", encoding="utf-8")
            alias = Path(directory) / "alias.json"
            alias.hardlink_to(deepdive)
            args = ["--replay-aggregate", str(replay), "--deepdive-aggregate", str(deepdive)]
            for output in (replay, deepdive, alias):
                with self.subTest(output=output), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit) as error:
                        stop_replay.main([*args, "--output", str(output)])
                    self.assertEqual(error.exception.code, 2)
                    self.assertEqual(output.read_text(encoding="utf-8"), "{}")

    def test_two_replays_are_identical_and_never_mutate_inputs(self):
        from verrun import stop_replay

        scenarios = stop_replay.synthetic_benchmark_scenarios(FIXED_NOW)
        snapshot = deepcopy(scenarios)
        first = stop_replay.run_replay(scenarios)
        second = stop_replay.run_replay(scenarios)
        self.assertEqual(first, second)
        self.assertEqual(scenarios, snapshot)
        # Every synthetic scenario is explicitly flagged synthetic=True.
        self.assertTrue(all(row.get("synthetic") is True for row in first["results"]))
        # 4 writer candidates + 7 quota candidates + negative safety guards.
        writer_rows = [r for r in first["results"] if r["group"] == "writer_no_changes"]
        quota_rows = [r for r in first["results"] if r["group"] == "quota"]
        guard_rows = [r for r in first["results"] if r["group"] == "safety_guard"]
        self.assertEqual(len(writer_rows), 4)
        self.assertEqual(len(quota_rows), 7)
        self.assertGreaterEqual(len(guard_rows), 6)
        self.assertTrue(all(r["action"] is None and r["category"] == "owner_required" for r in guard_rows))

    def test_reconcile_aggregates_matches_109_102_7_and_rejects_62_as_target(self):
        from verrun import stop_replay

        replay_agg = {
            "all_109_events_strict_actual_quota": {
                "total_stops": 109,
                "categories": {"owner_required": 72, "preapproved_budget": 33, "autonomous": 4},
                "breakdown": [
                    {"reason": "extra_calls", "category": "preapproved_budget", "count": 27},
                    {"reason": "model_call_limit", "category": "preapproved_budget", "count": 6},
                    {"reason": "writer_no_changes", "category": "autonomous", "count": 4},
                    {"reason": "quota", "category": "owner_required", "count": 7},
                ],
            },
            "all_109_events_optimistic_quota_known": {
                "total_stops": 109,
                "categories": {"owner_required": 65, "preapproved_budget": 33, "autonomous": 11},
            },
            "dedup_102_events_optimistic_quota_known": {
                "total_stops": 102,
                "categories": {"owner_required": 58, "preapproved_budget": 33, "autonomous": 11},
            },
            "writer_no_changes_with_replays_marker": {"with_marker": 4, "total": 4},
            "quota_events_with_reported_resets_at": {"with_resets_at": 7, "total": 7},
            "fable_claimed": {"without_new_consent": 18, "plus_call_budget": 51, "plus_baseline_prepared": 62, "total": 109},
        }
        deepdive = {
            "stop_events_breakdown": {
                "events_to_status": {"BLOCKED": 73, "PAUSED": 36},
                "self_transitions_from_eq_to": {"BLOCKED": 7},
                "blocked_paused_all_incl_self": 109,
                "blocked_paused_from_ne_to": 102,
                "reasons_blocked_paused_incl_self": {"baseline_changed": 11, "extra_calls": 27, "model_call_limit": 6,
                                                     "writer_no_changes": 4, "quota": 7},
            }
        }
        rec = stop_replay.reconcile_aggregates(replay_agg, deepdive)
        self.assertEqual(rec["totals"]["all_events"], 109)
        self.assertEqual(rec["totals"]["unique_transitions"], 102)
        self.assertEqual(rec["totals"]["self_transitions"], 7)
        self.assertEqual(rec["totals"]["failed_events"], 0)
        self.assertEqual(rec["strict_autonomous"], 4)
        self.assertEqual(rec["conditional_autonomous"], 11)
        self.assertEqual(rec["budget_candidates"], 33)
        self.assertFalse(rec["estimate_62_valid_target"])
        self.assertIsNone(rec["documented_saved_model_calls"])


if __name__ == "__main__":
    unittest.main()
