"""A synthetic planner follows a repository lesson. No claim about real model success rates."""
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_resilience as resilience
import test_verrun as legacy
from verrun import lessons
from verrun.core import json_sha


RULE = "Reject an empty path before encoding it."
PLAN_STEP = "Validate that the path is nonempty before encoding it."
FINDING = {"text": "The plan encodes an empty path.", "severity": "blocking", "edits": [legacy.PROD_PATH]}


class LessonEffectTest(resilience.Fixture):
    def setUp(self):
        super().setUp()
        self.enterContext(redirect_stdout(StringIO()))
        invoke = self.providers.invoke

        def plan_with_hint(role, model, prompt, cwd, schema):
            result = invoke(role, model, prompt, cwd, schema)
            stage = result.data["stage"]
            if stage == "consolidate" or (stage == "plan" and RULE in prompt):
                result.data["report"] = f"## Plan\n{PLAN_STEP}\n"
            elif (stage, role) == ("review", "tester") and PLAN_STEP not in prompt:
                result.data.update(verdict="CHANGES_REQUIRED", findings=[FINDING])
            return result

        self.providers.invoke = plan_with_hint

    def finish(self, title):
        seen = len(self.providers.seen)
        checked = len(self.gates.calls)
        flow = self.base.flow(self.base.register(title))
        flow.call_limit = 12
        flow.refine()
        flow.approve("baseline", self.base.fixture.confirm)
        flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        flow.approve("plan", self.base.fixture.confirm)
        flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertTrue(flow.has_approval("baseline") and flow.has_approval("plan"))
        self.assertEqual(flow.call_limit, 12)
        flow.collect_runs()
        return flow, Counter(stage for stage, *_ in self.providers.seen[seen:]), self.gates.calls[checked:]

    def test_a_followed_lesson_saves_the_revision_round_and_moves_nothing_else(self):
        first, first_calls, first_gates = self.finish("Keep path encoding stable")
        _, control, _ = self.finish("Keep query encoding stable")
        self.assertEqual(control, first_calls)
        lessons.record_lesson(self.root, task_id="F001", title="Empty path", rule=RULE,
                              roles=["planner"], paths=[legacy.PROD_PATH])
        told, calls, gates = self.finish("Keep fragment encoding stable")
        self.assertEqual(first_calls - calls, Counter(rereview=2, consolidate=1))
        self.assertEqual(calls - first_calls, Counter())
        self.assertEqual(first_gates, ["red", "green"])
        self.assertEqual(gates, first_gates)
        for key in ("test_files", "implementation_files"):
            self.assertEqual(told.task[key], first.task[key])
        self.assertEqual(set(told.data["edits"]), set(first.data["edits"]))
        self.assertNotIn("lesson_context_sha256", first.approval_value("baseline"))
        self.assertEqual(told.approval_value("baseline")["lesson_context_sha256"],
                         json_sha(told.data["lesson_context"]))
        self.assertEqual([(run["stage"], run["slot"], list(run["lessons"]))
                          for run in told.data["runs"] if run.get("lessons")], [("plan", "planner", ["L001"])])
