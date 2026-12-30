"""Decisions for a live batch, from the queue snapshot to the last check before dispatch."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.cli_commands.batch_decisions import Step, first_eligible, next_step, select_pending


class BatchStepTest(unittest.TestCase):
    def test_empty_batch_needs_no_isolation(self):
        for available in (False, True):
            self.assertEqual(next_step([], {"F001"}, isolated=True, unattended_available=available), Step("empty"))

    def test_isolation_stop_precedes_unmet_dependencies_and_names_the_first_waiter(self):
        pending = [("F002", {"dependencies": ["F001"]}), ("F003", {"dependencies": ["F002"]})]
        for isolated in (False, True):
            step = next_step(pending, set(), isolated=isolated, unattended_available=False)
            self.assertEqual(step, Step("isolation_required", pending[0]))
        self.assertEqual(next_step(pending, set(), isolated=True, unattended_available=True),
                         Step("unmet_dependencies"))

    def test_priority_then_id_among_ready_tasks_in_preview_and_live_batch(self):
        tasks = {"F004": {"priority": "P1"}, "F003": {"priority": "P1"}, "F001": {},
                 "F002": {"priority": "P0", "dependencies": ["F003"]}}
        pending, completed = select_pending(tasks, dict.fromkeys(tasks, "BACKLOG"))
        before = deepcopy((pending, completed))
        first = first_eligible(pending, completed)
        self.assertEqual(first, ("F003", tasks["F003"]))
        self.assertEqual(next_step(pending, completed, isolated=True, unattended_available=False),
                         Step("isolation_required", first))
        self.assertEqual(next_step(pending, completed, isolated=False, unattended_available=True), Step("run", first))
        step = next_step(pending, completed, isolated=True, unattended_available=True)
        self.assertEqual(step, Step("check_stage", first))
        self.assertEqual(step.after_stage("BACKLOG"), Step("resume", first))
        self.assertEqual((pending, completed), before)
        pending.remove(first)
        completed.add("F003")
        self.assertEqual(next_step(pending, completed, isolated=True, unattended_available=True),
                         Step("check_stage", ("F002", tasks["F002"])))

    def test_fresh_interruption_never_skips_to_the_next_task(self):
        pending = [("F001", {}), ("F002", {})]
        step = next_step(pending, set(), isolated=True, unattended_available=True)
        for stage in ("BLOCKED", "FAILED", "PAUSED", "CANCELLED"):
            with self.subTest(stage=stage):
                self.assertEqual(step.after_stage(stage), Step("interrupted_stage", pending[0]))
        self.assertEqual(step.after_stage("IMPLEMENTATION"), Step("resume", pending[0]))

    def test_stage_cannot_turn_a_stop_or_an_ordinary_run_into_a_resume(self):
        for available in (False, True):
            step = next_step([("F001", {})], set(), isolated=False, unattended_available=available)
            with self.assertRaises(ValueError):
                step.after_stage("BACKLOG")
