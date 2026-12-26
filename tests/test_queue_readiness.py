"""A readable state file alone never authorizes a model call or a deep approval."""
import json
from pathlib import Path
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import core, views
from verrun.cli_commands import batch_queue
from verrun.workflow import Workflow


class QueueReadinessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = self.root / ".verrun/local"
        self.task = {"id": "F001", "kind": "feature", "directory": ".verrun/tasks/F001"}
        self.state = core.State(self.local / "F001", self.task, "standard")
        self.cfg = tomllib.loads(core.SETTINGS.read_text())
        self.cfg["verrun"].update(subscription_confirmed=True, claude_authorized=False)
        self.cfg["quality"] = {}
        self.cfg["roles"]["documentation"] = self.cfg["roles"]["security_reviewer"].copy()
        self.cfg["file_rules"] = core.file_rules({
            "source_extensions": [".py"], "production_directories": ["src"], "test_directories": ["tests"],
            "documentation_extensions": [".md"], "documentation_files": ["README.md"],
            "documentation_directories": ["docs"],
        })

    def preview(self, **changes):
        self.state.file.parent.mkdir(parents=True, exist_ok=True)
        self.state.file.write_text(json.dumps({**self.state.data, **changes}))
        return batch_queue.inspect_queue(
            self.root, self.cfg, self.local, tasks={"F001": self.task}, priority=None, pipeline=None,
            isolated=True, args=SimpleNamespace(), unattended_available=True,
            state_reader=lambda task: core.State(self.state.directory, task))

    def test_deep_approval_still_requires_owner_in_isolation(self):
        for stage in ("PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"):
            with self.subTest(stage=stage):
                doc = self.preview(stage=stage, refinement={"risk": "deep"})
                self.assertFalse(doc["execution_ready"])
                self.assertEqual(doc["execution_blockers"], ["owner_approval_required"])
                self.assertTrue(self.preview(stage=stage, refinement={"risk": "security"})["execution_ready"])

    def test_docs_only_skip_tests_and_check_documentation_consent_including_fast_scope(self):
        detail = {"risk": "low", "outcome": "ready", "verification": "green",
                  "test_files": [], "implementation_files": ["README.md"]}
        for stage in ("REFINED", "TEST_IMPLEMENTATION", "IMPLEMENTATION"):
            with self.subTest(stage=stage):
                doc = self.preview(stage=stage, pipeline="fast", refinement=detail)
                flow = Workflow(self.root, self.cfg, self.task.copy(), core.State(self.state.directory, self.task),
                                None, None)
                self.assertEqual(flow.implementation_role(), "documentation")
                self.assertEqual(views.roles_for(flow, stage), ["documentation"])
                self.assertEqual(doc["tasks"][0]["next_roles"], ["documentation"])
                self.assertFalse(doc["execution_ready"])
                self.assertEqual(doc["execution_blockers"], ["claude_authorization_required"])
        self.cfg["verrun"]["claude_authorized"] = True
        self.assertTrue(self.preview(stage="REFINED", pipeline="fast", refinement=detail)["execution_ready"])
        detail["implementation_files"].append("src/example.py")
        mixed = self.preview(stage="REFINED", pipeline="fast", refinement=detail)
        self.assertEqual(mixed["tasks"][0]["next_roles"], ["developer"])
        self.assertEqual(mixed["execution_blockers"], ["owner_approval_required"])

    def test_unknown_override_is_not_an_assigned_model(self):
        doc = self.preview(provider_override={"provider": "removed", "model": "retired"})
        self.assertFalse(doc["execution_ready"])
        self.assertEqual(doc["execution_blockers"], ["model_assignment_unknown"])

    def test_minimal_status_and_stale_review_do_not_need_a_project_configuration(self):
        self.assertEqual(views.roles_for(SimpleNamespace(), "BACKLOG"), ["refiner"])
        flow = SimpleNamespace(data={"security_final_review": {"verdict": "APPROVED",
                                                               "binding": {"diff_hash": "old"}},
                                     "verified_candidate": "new"}, security_review=lambda: True)
        self.assertEqual(views.roles_for(flow, "IMPLEMENTATION"), ["developer"])
        self.assertEqual(views.roles_for(flow, "FINAL_REVIEW"), ["security_reviewer", "code_reviewer"])

    def test_unknown_stage_and_unreadable_nested_state_never_look_ready(self):
        for fields in ({"stage": "UNSUPPORTED"}, {"events": {"bad": 1}}, {"runs": [None]},
                       {"timing": {"active": {"pid": "bad"}}}, {"approvals": None},
                       {"refinement": {"risk": []}}):
            with self.subTest(fields=fields):
                doc = self.preview(**fields)
                self.assertEqual(doc["queue_status"], "unknown")
                self.assertIsNone(doc["first_eligible_id"])
                self.assertFalse(doc["execution_ready"])
                self.assertEqual(doc["execution_blockers"], ["task_state_unavailable"])
                self.assertFalse(doc["tasks"][0]["execution_ready"])

    def test_standard_scope_checks_consent_for_later_roles_before_starting_the_planner(self):
        from verrun.cli_commands.automatic_run import claude_unauthorized

        self.cfg["pipelines"]["standard"]["assign"] = {}
        for name, config in self.cfg["roles"].items():
            if name != "documentation":
                config.update(provider="codex", model="example")
        detail = {"risk": "low", "outcome": "ready", "verification": "green",
                  "test_files": [], "implementation_files": ["README.md"]}
        doc = self.preview(stage="REFINED", refinement=detail)
        flow = Workflow(self.root, self.cfg, self.task.copy(), core.State(self.state.directory, self.task),
                        SimpleNamespace(claude=False), None)
        self.assertEqual(claude_unauthorized(flow, flow.planned_calls()), ["documentation"])
        self.assertEqual(doc["tasks"][0]["next_roles"], ["planner"])
        self.assertFalse(doc["execution_ready"])
        self.assertEqual(doc["tasks"][0]["role_blockers"],
                         [{"role": "documentation", "reasons": ["claude_authorization_required"]}])
        self.cfg["verrun"]["claude_authorized"] = True
        self.assertTrue(self.preview(stage="REFINED", refinement=detail)["execution_ready"])
