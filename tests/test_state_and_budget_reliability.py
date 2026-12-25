"""State reset matrix, OpenAPI+migration approval boundaries, and call-budget crash/snapshot reliability."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import call_budget, diagnostics, state_reset, views
from verrun.call_budget import Unauthorized
from verrun.cli_commands import approval_rules
from verrun.controller import Controller, ReadOnlyController
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.review_tracking import ReviewRound
from verrun.rules import OWNER
from verrun.workflow import Workflow


class StateAndBudgetReliabilityTest(unittest.TestCase):
    def make_flow(self, fixture="python-project"):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        shutil.copytree(Path(__file__).parent / f"fixtures/{fixture}", root, dirs_exist_ok=True)
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                "implementation_files": ["src/calc.py"], "test_files": ["tests/test_calc.py"],
                "verification": "green", "pipeline": "standard"}
        spec_dir = root / task["directory"]
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "spec.md").write_text("# F001\n\n## Problem\nTest\n")
        state = State(root / ".verrun/local/F001", task)
        state.save()
        flow = Workflow(root, cfg, task, state, None, None)
        return root, cfg, task, flow

    def test_require_refinement_clears_governing_state_and_keeps_history(self):
        root, cfg, task, flow = self.make_flow()
        flow.data.update({
            "stage": "FINAL_REVIEW",
            "events": [{"from": "BACKLOG", "to": "REFINING", "at": "t0", "note": "start"}],
            "runs": [{"stage": "plan", "verdict": "DELIVERED"}],
            "finding_registry": {"plan": {"architect": {
                "round": 1, "candidate": "old", "extensions": 0, "before": [],
                "entries": [{"id": "AR-001", "role": "architect", "text": "Old blocker",
                             "severity": "blocking", "first_round": 1, "last_round": 1, "status": "open"}],
            }}},
            "writer_reports": {"implement": {"summary": "old"}},
            "plan_files": {"sha256": "old", "entries": []},
            "plan_review_round": "rereview",
            "security_final_review": {"verdict": "APPROVED"},
            "auto_recheck": {"candidate": "old", "outcome": "pending"},
            "test_failures": [{"test": "old"}],
            "model_calls": {"planned": {"plan": 1}, "started": {"plan": 1}, "extra": 0},
            "clarified_unfinished": ["plan-planner-old"],
        })
        flow.state.save()
        flow.require_refinement("spec changed")
        reloaded = State(root / ".verrun/local/F001", task)
        for key in ("finding_registry", "writer_reports", "plan_files", "plan_review_round",
                    "security_final_review", "auto_recheck", "test_failures", "model_calls",
                    "clarified_unfinished"):
            self.assertNotIn(key, reloaded.data, key)
        # History stays preserved.
        self.assertTrue(len(reloaded.data["events"]) >= 2)
        self.assertEqual(reloaded.data["runs"], [{"stage": "plan", "verdict": "DELIVERED"}])
        # A new review round starts cleanly at round 1 with no stale blockers.
        rr = ReviewRound(reloaded.data, "plan", "architect", 1, "new_plan")
        self.assertEqual((rr.number, rr.open_ids), (1, []))
        # Diagnostics snapshot agrees there are no open findings.
        snap = diagnostics.snapshot(root / ".verrun/local/F001", "F001")
        self.assertEqual(snap["open_findings"], [])
        self.assertEqual(snap["stage"], "BACKLOG")

    def test_new_baseline_and_reverify_reset_exact_authority_subsets(self):
        data = {
            "stage": "FINAL_REVIEW",
            "events": [{"to": "FINAL_REVIEW"}],
            "runs": [{"stage": "plan"}],
            "refinement": {"outcome": "ready"},
            "plan": {"sha256": "p1"},
            "plan_files": {"sha256": "p1"},
            "finding_registry": {"plan": {"architect": {"entries": []}}, "final": {"code_reviewer": {"entries": []}}},
            "writer_reports": {"implement": {}},
            "security_final_review": {"verdict": "APPROVED"},
            "auto_recheck": {"outcome": "pending"},
            "approvals": {"baseline": {"actor": OWNER}, "plan": {"actor": OWNER}, "final": {"actor": OWNER}},
            "scope_extensions": [{"id": 1}],
        }
        base_copy = deepcopy(data)
        state_reset.reset_for_new_baseline(base_copy)
        self.assertEqual(base_copy["stage"], "REFINED")
        self.assertIn("refinement", base_copy)
        self.assertIn("events", base_copy)
        self.assertIn("scope_extensions", base_copy)
        for key in ("plan", "plan_files", "finding_registry", "writer_reports", "security_final_review", "auto_recheck"):
            self.assertNotIn(key, base_copy)

        rev_copy = deepcopy(data)
        state_reset.reset_for_reverify(rev_copy)
        self.assertIn("plan", rev_copy)
        self.assertIn("plan", rev_copy["finding_registry"])
        self.assertNotIn("final", rev_copy["finding_registry"])
        self.assertNotIn("final", rev_copy["approvals"])
        self.assertNotIn("security_final_review", rev_copy)
        self.assertNotIn("auto_recheck", rev_copy)

    def test_legacy_state_json_without_new_keys_loads_cleanly(self):
        root, cfg, task, flow = self.make_flow()
        legacy = {
            "task_id": "F001", "stage": "PAUSED", "resume_stage": "PLANNING",
            "events": [{"from": "PLANNING", "to": "PAUSED", "at": "t0", "note": "Interrupted"}],
            "approvals": {}, "reviews": {}, "edits": {}, "gates": [], "corrections": 0, "plan_revisions": 0,
        }
        flow.state.file.write_text(json.dumps(legacy))
        reloaded = State(root / ".verrun/local/F001", task)
        self.assertEqual(reloaded.data["stage"], "PAUSED")
        snap = diagnostics.snapshot(root / ".verrun/local/F001", "F001")
        self.assertEqual((snap["stage"], snap["open_findings"]), ("PAUSED", []))

    def test_snapshot_failure_leaves_started_counter_untouched(self):
        root, cfg, task, flow = self.make_flow()
        calls = [{"stage": "plan", "role": "planner", "provider": "codex", "model": "m", "effort": "high"}]
        flow.data.update({
            "stage": "PLANNING",
            "baseline": {"commit": "a" * 40, "fingerprint": "f", "manifest": {}, "untracked": []},
            "task_hash": "t", "policy_hash": "p",
            "refinement": {"outcome": "ready", "risk": "normal", "paths": [], "test_files": [],
                           "implementation_files": [], "findings": [], "verification": "green"},
        })
        flow.grant(calls)
        with patch.object(flow, "make_model_snapshot", side_effect=OSError("disk full")), \
             patch.object(flow, "ready"), \
             patch.object(flow, "require_independent_provider"), \
             patch.object(flow, "binding", return_value={"baseline": "a" * 40}):
            with self.assertRaises(OSError):
                flow.invoke("plan", "planner")
        reloaded = State(root / ".verrun/local/F001", task)
        self.assertEqual(reloaded.data["model_calls"]["started"], {})
        self.assertEqual(flow.calls_made(), 0)

    def test_unclarified_crash_requires_owner_input_before_charging_new_call(self):
        root, cfg, task, flow = self.make_flow()
        flow.grant([{"stage": "plan", "role": "planner", "provider": "codex", "model": "m", "effort": "high"},
                    {"stage": "correct", "role": "developer", "provider": "codex", "model": "m", "effort": "high"}])
        crashed = flow.state.directory / "plan-planner-crash"
        crashed.mkdir()
        (crashed / "result.json").write_text(json.dumps({"stage": "plan", "unfinished": True, "failure_kind": "interrupted"}))
        # on-disk start is reflected immediately in beyond_approved even if state.json missed save (1 on disk + 1 proposed = 2).
        started, extra = flow.beyond_approved([{"stage": "plan", "role": "planner", "provider": "codex", "model": "m", "effort": "high"}])
        self.assertEqual(started["plan"], 2)
        self.assertEqual(len(extra), 1)
        # Without owner clarification, spending another call stops with Unauthorized.
        flow.auto = True
        with self.assertRaisesRegex(Unauthorized, "unknown outcome.*plan-planner-crash"):
            flow.spend([{"stage": "correct", "role": "developer", "provider": "codex", "model": "m", "effort": "high"}], reserve=True)
        # After explicit owner confirmation, clarification is recorded and the same crash does not re-prompt.
        asked = []
        flow.confirm_crash = lambda crashes: asked.append(crashes) or True
        flow.spend([{"stage": "correct", "role": "developer", "provider": "codex", "model": "m", "effort": "high"}], reserve=True)
        self.assertEqual(len(asked), 1)
        self.assertEqual(flow.data["clarified_unfinished"], ["plan-planner-crash"])
        flow.spend([{"stage": "correct", "role": "developer", "provider": "codex", "model": "m", "effort": "high"}], reserve=True)
        self.assertEqual(len(asked), 1)

    def test_contract_plus_migration_requires_owner_even_after_expansion_or_baseline_drift(self):
        root, cfg, task, flow = self.make_flow()
        cfg["contracts"] = {"openapi": {"api/openapi.yaml": "authoritative_editable"}}
        cfg["workspace"]["files"] = [*cfg["workspace"]["files"], "api/openapi.yaml"]
        cfg["quality"]["migrations"] = [{"tool": "liquibase", "locations": ["db/changelog"],
                                         "master": "db/changelog/master.xml"}]
        flow.data.update({
            "baseline": {"commit": "a" * 40, "fingerprint": "f", "manifest": {}, "untracked": []},
            "task_hash": "t", "policy_hash": flow.policy_hash(),
        })
        api_only = {"implementation_files": ["api/openapi.yaml"], "test_files": []}
        mig_only = {"implementation_files": ["db/changelog/001.xml"], "test_files": []}
        both = {"outcome": "ready", "risk": "normal", "verification": "green",
                "implementation_files": ["api/openapi.yaml", "db/changelog/001.xml"], "test_files": []}
        self.assertIsNone(flow.contract_migration_warning(api_only))
        self.assertIsNone(flow.contract_migration_warning(mig_only))
        self.assertIn("OpenAPI", flow.contract_migration_warning(both))
        # Auto approval refuses combined scope without a person.
        pending = approval_rules.Pending(label=approval_rules.SCOPE, person=False,
                                         scope_warning=flow.contract_migration_warning(both))
        self.assertIn("OpenAPI", approval_rules.refusal(pending))
        # An automatic actor approval saved before scope added migration does NOT satisfy has_approval("baseline").
        flow.data["refinement"] = both
        flow.data["approvals"]["baseline"] = {"actor": "verrun run --auto", "binding": flow.approval_value("baseline")}
        self.assertFalse(flow.has_approval("baseline"))
        flow.data["approvals"]["baseline"]["actor"] = OWNER
        self.assertTrue(flow.has_approval("baseline"))

    def test_terminal_json_and_ide_agree_on_stop_code_and_next_action(self):
        root, cfg, task, flow = self.make_flow()
        flow.data.update({
            "stage": "PAUSED", "resume_stage": "PLANNING", "pipeline": "standard",
            "refinement": {"outcome": "ready", "risk": "normal", "paths": [], "verification": "green",
                           "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]},
            "events": [{"from": "PLANNING", "to": "PAUSED", "at": "2026-12-25T10:00:00+00:00",
                        "note": "Interrupted by owner; saved checkpoint, rerun resume"}],
        })
        flow.pipeline = "standard"
        flow.state.save()
        status_json = views.status(flow)
        term_text = views.status_text(status_json)
        ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: {})
        ctrl = Controller(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: {})
        # Register task into local/tasks so Controller.task_state finds it.
        tdir = root / ".verrun/local/tasks/F001"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "intake.json").write_text(json.dumps({"id": "F001", "kind": "feature", "priority": "normal",
                                                      "title": "Test", "imported": False, "dependencies": []}))
        (tdir / "spec.md").write_text("# F001\n")
        ro_status = ro.call("status", {"task": "F001"})
        ide_status = ctrl.call("status", {"task": "F001"})
        self.assertEqual(status_json["stop_code"], ro_status["stop_code"])
        self.assertEqual(status_json["stop_code"], ide_status["stop_code"])
        self.assertEqual(status_json["next"], ide_status["next"])
        self.assertIn("resume F001", term_text)


if __name__ == "__main__":
    unittest.main()
