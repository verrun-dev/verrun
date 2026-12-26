"""Direct tests for task_views.next_steps, shared status consistency, A5.1, M6, and AoE mapping."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from time import monotonic
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import status_views, views
from verrun.cli import cli
from verrun.controller import Controller, ReadOnlyController
from verrun.core import State, load_config
from verrun.task_views import next_steps as ns
from verrun.task_views.stop_decisions import continuation_decision
from verrun.workflow import Workflow


def _cmd(verb, *extra, live=False):
    return " ".join([cli(), verb, "F001", *extra])


def _snapshot_tree(folder: Path) -> dict[str, tuple[int, int, bytes]]:
    snap = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[p.relative_to(folder).as_posix()] = (st.st_mtime_ns, st.st_size, p.read_bytes())
    return snap


def _aoe_state_from_status(info: dict) -> str:
    """Reference mapping from existing Verrun JSON status to AoE state without terminal regexes."""
    timing = info.get("timing") or {}
    if timing.get("activity") == "working":
        return "running"
    if info.get("stage") in {"COMPLETED", "CANCELLED"}:
        return "done"
    if info.get("needs_approval") or info.get("stop_code") in {
        "call_limit", "correction_limit", "plan_limit", "scope_extension", "baseline_changed",
        "attention", "blocked", "failed", "paused", "approval",
    }:
        return "waiting"
    return "idle"


class NextStepsUnitTest(unittest.TestCase):
    def test_no_delivery_lookup_without_a_visible_stop_block(self):
        with patch.object(views, "safe_text") as safe:
            for stage in ("COMPLETED", "CANCELLED", "IMPLEMENTATION"):
                with self.subTest(stage=stage):
                    self.assertIsNone(views.stop_block(None, {"stage": stage}))
            for stage in ("COMPLETED", "CANCELLED"):
                self.assertIsNone(views.stop_block(None, {"stage": stage}, setup=("Consent", "resume")))
            safe.assert_not_called()

    def test_stale_task_supersedes_old_failure_even_without_attention(self):
        data = {"stage": "FAILED", "stale": True,
                "events": [{"from": "IMPLEMENTATION", "to": "FAILED", "note": "old failure"}]}
        self.assertEqual(ns.stopped_reason(data), ns.DRIFT)
        self.assertEqual(ns.stopped_reason({**data, "stale": False}), "old failure")

    def make_flow(self, *, subscription=True, data=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
        if not subscription:
            (root / ".verrun/verrun.local.toml").write_text(
                "[verrun]\nsubscription_confirmed = false\nclaude_authorized = true\n"
            )
        else:
            (root / ".verrun/verrun.local.toml").write_text(
                "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
            )
        cfg = load_config(root / ".verrun/verrun.toml")
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                "priority": "P2", "title": "Calc", "imported": False, "dependencies": []}
        tdir = root / task["directory"]
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "SPEC.md").write_text("# F001 · Calc\n")
        (tdir / "intake.json").write_text(json.dumps(task))
        state = State(root / ".verrun/local/F001", task)
        if data:
            state.data.update(data)
        state.save()
        flow = Workflow(root, cfg, task, state, None, None)
        return root, cfg, task, flow

    def test_with_setup_first_preserves_requires_limit_and_orders_commands(self):
        step = {"text": "Raise limit.", "requires_limit": True,
                "commands": [f"{cli()} resume F001 --auto --max-calls N"]}
        wrapped = ns.with_setup_first(step, needs_setup=True, launcher=cli())
        self.assertIs(wrapped["requires_limit"], True)
        self.assertEqual(wrapped["commands"], [f"{cli()} setup", f"{cli()} resume F001 --auto --max-calls N"])
        self.assertEqual(
            status_views.step_commands(wrapped),
            [f"{cli()} setup", f"Type {cli()} resume F001 --auto --max-calls N"],
        )

    def test_a51_missing_consent_and_exhausted_calls_keep_call_limit_and_setup_first(self):
        root, cfg, task, flow = self.make_flow(subscription=False, data={
            "stage": "PAUSED",
            "resume_stage": "IMPLEMENTATION",
            "pipeline": "standard",
            "autonomy": {"limit": 6},
            "refinement": {"outcome": "ready", "risk": "low", "verification": "green",
                           "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]},
            "events": [{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "2026-12-26T10:00:00+00:00",
                        "note": "Model call limit reached: 6 of 6 used"}],
            "runs": [{"stage": "implement"} for _ in range(6)],
        })
        info = views.status(flow, settled=True)
        self.assertEqual(info["status_version"], 1)
        self.assertEqual(info["stop_code"], "call_limit")
        self.assertIs(info["next"]["requires_limit"], True)
        setup_cmd = f"{cli()} setup"
        resume_cmd = f"{cli()} resume F001 --auto --max-calls N"
        self.assertEqual(info["next"]["commands"], [setup_cmd, resume_cmd])
        rendered = status_views.status_text(info)
        self.assertIn(setup_cmd, rendered)
        self.assertIn("Type " + resume_cmd, rendered)
        self.assertNotIn("Type " + setup_cmd, rendered)
        block = views.stop_block(flow, info)
        self.assertEqual(block[-1][2], [setup_cmd, "Type " + resume_cmd])

    def test_active_controller_never_advises_restart_or_resume(self):
        root, cfg, task, flow = self.make_flow(data={
            "stage": "IMPLEMENTATION",
            "pipeline": "standard",
            "timing": {"active_seconds": 12.0, "extra_call_wait_seconds": 0.0,
                       "active": {"since": monotonic(), "pid": os.getpid()}},
            "events": [{"from": "PLAN_APPROVAL_REQUIRED", "to": "IMPLEMENTATION",
                        "at": "2026-12-26T10:00:00+00:00", "note": "Started"}],
        })
        info = views.status(flow, settled=True)
        self.assertEqual(info["timing"]["activity"], "working")
        self.assertIsNone(info["stop_code"])
        self.assertEqual(info["next"]["commands"], [f"{cli()} status F001"])
        self.assertNotIn("resume", " ".join(info["next"]["commands"]))
        self.assertEqual(_aoe_state_from_status(info), "running")

    def test_unclarified_interrupted_call_is_never_marked_ready_for_auto_retry(self):
        root, cfg, task, flow = self.make_flow(data={
            "stage": "PAUSED",
            "resume_stage": "IMPLEMENTATION",
            "pipeline": "standard",
            "events": [{"from": "IMPLEMENTATION", "to": "PAUSED",
                        "at": "2026-12-26T10:00:00+00:00",
                        "note": "Interrupted"}],
            "runs": [{"stage": "implement", "unfinished": True,
                      "artifact_directory": "implement-developer-lost"}],
        })
        facts = views.StopFacts(flow.data, flow=flow)
        self.assertTrue(facts.unknown_outcome)
        decision = continuation_decision(facts, calls_remaining_in_allowance=5, preapproved_extra_calls=5)
        self.assertEqual((decision.category, decision.action, decision.condition),
                         ("owner_required", None, "unknown_outcome_requires_owner"))
        info = views.status(flow, settled=True)
        self.assertEqual(info["stop_code"], "paused")
        self.assertNotIn("--auto", " ".join(info["next"]["commands"]))
        ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
        ro_info = ro.call("status", {"task": "F001"})
        self.assertEqual(ro_info["stop_code"], "paused")
        self.assertEqual(ro_info["schema_version"], 1)

    def test_repeated_status_reads_do_not_write_to_task_state(self):
        root, cfg, task, flow = self.make_flow(data={
            "stage": "PAUSED",
            "resume_stage": "IMPLEMENTATION",
            "pipeline": "standard",
            "events": [{"from": "IMPLEMENTATION", "to": "PAUSED",
                        "at": "2026-12-26T10:00:00+00:00",
                        "note": "Interrupted by owner; saved checkpoint"}],
        })
        local_dir = root / ".verrun/local"
        before = _snapshot_tree(local_dir)
        ctrl = Controller(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
        ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
        for _ in range(3):
            s1 = views.status(flow, settled=True)
            s2 = ctrl.call("status", {"task": "F001"})
            s3 = ro.call("status", {"task": "F001"})
            self.assertEqual(s1["stop_code"], s2["stop_code"])
            self.assertEqual(s1["stop_code"], s3["stop_code"])
            self.assertEqual(s1["next"], s2["next"])
        after = _snapshot_tree(local_dir)
        self.assertEqual(before, after)

    def test_cancelled_and_completed_and_settled_difference(self):
        # Cancelled with stale drift: settled=True clears approval wait, settled=False preserves legacy view.
        data = {
            "stage": "CANCELLED",
            "stale": True,
            "approvals": {"baseline": {"at": "2026-12-26T09:00:00+00:00"}},
            "events": [{"from": "IMPLEMENTATION", "to": "CANCELLED",
                        "at": "2026-12-26T10:00:00+00:00", "note": "Requested from terminal"}],
        }
        common = dict(
            changes_reader=lambda: {"action": "approve_baseline"},
            timing_reader=lambda d, appr: {"activity": "waiting_for_approval" if appr else "cancelled",
                                           "approval": appr},
            next_reader=lambda ch: {"text": "Next", "commands": [_cmd("resume")]},
            status_cmd=_cmd("status"),
            stop_code_reader=lambda d, att, w, f: "baseline_changed" if d.get("stale") else None,
        )
        unsettled = ns.resolve_status_state(data, settled=False, **common)
        settled = ns.resolve_status_state(data, settled=True, **common)
        self.assertEqual(unsettled["waiting"], "new baseline")
        self.assertIsNone(settled["waiting"])

    def test_unsettled_drift_keeps_approval_even_if_settled_status_needs_refine(self):
        data = {"stage": "BLOCKED", "stale": True, "approvals": {}}
        common = dict(changes_reader=lambda: {"action": "refine"},
                      timing_reader=lambda d, approval: {"activity": "idle", "approval": approval},
                      next_reader=lambda changes: {}, status_cmd=_cmd("status"),
                      stop_code_reader=lambda *args: "baseline_changed")
        self.assertEqual(ns.resolve_status_state(data, settled=False, **common)["waiting"], "new baseline")
        self.assertIsNone(ns.resolve_status_state(data, settled=True, **common)["waiting"])

    def test_aoe_mapping_distinguishes_all_states_without_regex(self):
        cases = (
            ({"stage": "IMPLEMENTATION", "timing": {"activity": "working"}, "needs_approval": None,
              "stop_code": None}, "running"),
            ({"stage": "REFINED", "timing": {"activity": "waiting_for_approval"}, "needs_approval": "scope",
              "stop_code": "approval"}, "waiting"),
            ({"stage": "PAUSED", "timing": {"activity": "paused"}, "needs_approval": None,
              "stop_code": "call_limit"}, "waiting"),
            ({"stage": "FAILED", "timing": {"activity": "failed"}, "needs_approval": None,
              "stop_code": "failed"}, "waiting"),
            ({"stage": "COMPLETED", "timing": {"activity": "completed"}, "needs_approval": None,
              "stop_code": None}, "done"),
            ({"stage": "CANCELLED", "timing": {"activity": "cancelled"}, "needs_approval": None,
              "stop_code": None}, "done"),
        )
        for info, expected in cases:
            with self.subTest(info=info):
                self.assertEqual(_aoe_state_from_status(info), expected)


if __name__ == "__main__":
    unittest.main()
