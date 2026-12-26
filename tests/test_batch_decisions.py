"""Queue choice, role consent and source evidence are separate decisions."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import core
from verrun.cli_commands import batch_decisions as decisions, batch_queue


class BatchDecisionTest(unittest.TestCase):
    def test_importing_decisions_does_not_import_the_checkout_reader_or_workflow(self):
        code = (f"import sys, json; sys.path.insert(0, {str(SRC)!r}); "
                "import verrun.cli_commands.batch_decisions; print(json.dumps(list(sys.modules)))")
        loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], text=True))
        for module in ("cli_commands.batch_queue", "core", "delivery", "metrics", "workflow", "providers", "main"):
            self.assertNotIn("verrun." + module, loaded)

    def test_cycle_includes_its_dependents_but_not_completed_or_missing_prerequisites(self):
        tasks = {"A": {"dependencies": ["B", "C", "D", "E", "F"]},
                 "B": {"dependencies": ["B"]}, "C": {"dependencies": ["A"]},
                 "D": {"dependencies": ["A"]}, "E": {"priority": "P1"}, "G": {}, "H": {}}
        stages = dict.fromkeys(tasks, "BACKLOG")
        stages.update(C="COMPLETED", D="CANCELLED")
        pending, completed = decisions.select_pending(tasks, stages, priority="P2")
        cyclic = decisions.dependency_cycles(tasks, {"C", "D"})
        self.assertEqual(cyclic, {"A", "B"})
        self.assertEqual(decisions.first_eligible(pending, completed)[0], "G")
        deps = decisions.blocking_dependencies("A", tasks["A"]["dependencies"], stages, dict(pending), cyclic)
        self.assertEqual([(d["id"], d["reason"]) for d in deps],
                         [("B", "cycle"), ("D", "cancelled"), ("E", "filtered_out"), ("F", "missing")])

    def test_long_dependency_chain_does_not_depend_on_python_recursion_depth(self):
        tasks = {str(i): {"dependencies": [str(i + 1)]} for i in range(2000)}
        self.assertEqual(decisions.dependency_cycles(tasks, set()), set())
        tasks["2000"] = {"dependencies": ["1999"]}
        self.assertEqual(decisions.dependency_cycles(tasks, set()), set(tasks))

    def test_later_roles_require_consent_but_only_next_roles_check_quota(self):
        batch = decisions.Batch(isolated=True, unattended_available=True, host_jdk=False, pipeline=None,
                                subscription=True, claude=False, now_epoch=10,
                                quota={"claude": {"status": "rejected", "resets_at": 20}})
        assigned = {"planner": "codex", "documentation": "claude"}
        self.assertEqual(decisions.role_blockers(batch, ["planner"], assigned),
                         [{"role": "documentation", "reasons": ["claude_authorization_required"]}])
        granted = replace(batch, claude=True)
        self.assertEqual(decisions.role_blockers(granted, ["planner"], assigned), [])
        self.assertEqual(decisions.role_blockers(granted, ["documentation"], assigned),
                         [{"role": "documentation", "reasons": ["provider_quota_exhausted"]}])
        self.assertEqual(decisions.role_blockers(replace(granted, now_epoch=20), ["documentation"], assigned), [])

    def test_unreadable_saved_baseline_is_not_treated_as_matching_or_skipped_for_second_task(self):
        cfg = tomllib.loads(core.SETTINGS.read_text())
        cfg["verrun"].update(subscription_confirmed=True, claude_authorized=True)
        cfg["workspace"] = {}
        baseline = {"commit": "saved", "manifest": {}}
        tasks = {key: {"id": key} for key in ("F001", "F002")}
        states = {"F001": {"stage": "IMPLEMENTATION", "baseline": baseline}, "F002": {"stage": "PLANNING"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            for result, expected in ((OSError("unreadable"), ["source_prerequisite_unverified"]),
                                     (dict(baseline, commit="changed"), ["baseline_drift"]), (baseline, [])):
                with self.subTest(expected=expected), patch.object(batch_queue, "identity", side_effect=[result]):
                    doc = batch_queue.inspect_queue(
                        root, cfg, root / ".verrun/local", tasks=tasks, priority=None, pipeline=None,
                        isolated=True, unattended_available=True, args=SimpleNamespace(),
                        state_reader=lambda task: SimpleNamespace(data=states[task["id"]]),
                    )
                    self.assertEqual(doc["first_eligible_id"], "F001")
                    self.assertEqual(doc["queue_status"], "eligible")
                    self.assertEqual(doc["execution_blockers"], expected)
                    self.assertEqual(doc["execution_ready"], not expected)
                    self.assertEqual(doc["tasks"][0]["execution_ready"], not expected)
                    self.assertTrue(doc["tasks"][1]["execution_ready"])
