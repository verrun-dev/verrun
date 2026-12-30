"""One real RED/GREEN task, fake writers and an explicit decision by its owner."""
from pathlib import Path
from threading import Event
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import commit, delivery, intake, views
from verrun.cli_commands import batch_policy
from verrun.core import Blocked, State, load_config
from verrun.green_approval import require_owner_tests
from verrun.policy.candidate import OWNER
from verrun.policy.owner_review import owner_review_only
from verrun.providers import AgentResult, ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow

SOURCE, TEST = "src/calc.py", "tests/test_calc.py"


class Writers:
    def __init__(self):
        self.cancel = Event()
        self.calls = []

    def invoke(self, role, model, prompt, cwd, schema):
        key, stage = re.match(r"Task (\S+) · (\S+) · ", prompt).groups()
        self.calls.append(stage)
        answer = dict(task_id=key, stage=stage, verdict="DELIVERED", changes=[], report="Fixed the sum.")
        if stage == "refine":
            answer["report"] = f"# {key} · Add\n\n" + "\n".join(
                f"## {heading}\n\nAddition should give the sum.\n" for heading in intake.HEADINGS)
            answer["refinement"] = dict(outcome="ready", risk="low", pipeline="fast", verification="red",
                                        title="Return the sum", paths=[SOURCE, TEST], test_files=[TEST],
                                        implementation_files=[SOURCE], red_suite="test_calc",
                                        findings=["src/calc.py:2 subtracts"])
        elif stage == "tests":
            before = "        self.assertEqual(double(3), 6)\n"
            after = before + f'\n    def test_sum(self):\n        self.assertEqual(add(2, 2), 4, "[{key} regression] sum")\n'
            answer["changes"] = [dict(path=TEST, before=before, after=after)]
        elif stage == "implement":
            answer["changes"] = [dict(path=SOURCE, before="return a - b", after="return a + b")]
        else:
            raise AssertionError(f"Unexpected model call {stage}")
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), answer, model["model"], {}, "fake")


class OwnerReviewTest(unittest.TestCase):
    def test_low_risk_only_by_explicit_choice_without_an_automatic_final(self):
        cfg = {"strictness": {"review": "none"}}
        data = {"refinement": {"risk": "low"}}
        self.assertTrue(owner_review_only(cfg, data))
        for other in ({}, {"strictness": {}}, {"strictness": {"review": "same-provider"}}):
            self.assertFalse(owner_review_only(other, data))
        with self.assertRaises(Blocked):
            owner_review_only({"strictness": {"review": "none", "approvals": "autonomous"}}, data)
        for risk in ("normal", "deep", "security", None):
            self.assertFalse(owner_review_only(cfg, {"refinement": {"risk": risk}}))
        for key in ("attempt", "adoption"):
            self.assertFalse(owner_review_only(cfg, {**data, key: 1}))
        for key in ("test_updates", "test_moves", "delete_files"):
            self.assertFalse(owner_review_only(cfg, {"refinement": {"risk": "low", key: ["x"]}}))

    def test_no_tests_or_missing_or_rejected_evidence_cannot_replace_a_review(self):
        gate = dict(gate="UNIT", passed=True, evidence="green-evidence-1", candidate="x", tests=1)
        data = dict(baseline=dict(commit="base", fingerprint="source"), verified_candidate="x", gates=[gate])
        for change in ({"tests": 0}, {"tests": True}, {"skipped": 1}, {"missing": True},
                       {"candidate": "other"}, {"passed": False}):
            with self.subTest(change=change), self.assertRaises(Blocked):
                require_owner_tests({**data, "gates": [{**gate, **change}]}, "x")
        with self.assertRaises(Blocked):
            require_owner_tests({**data, "final_review": {"verdict": "CHANGES_REQUIRED"}}, "x")

    def test_real_red_green_then_decline_and_resume_personally(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(tmp), XDG_CONFIG_HOME=str(tmp),
                                     GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull))
        root = tmp / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", root,
                        ignore=shutil.ignore_patterns("build", "local", "__pycache__"))
        for args in (["init", "-qb", "main"], ["config", "user.name", "Owner"],
                     ["config", "user.email", "owner@example.invalid"], ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.check_call(["git", *args], cwd=root)
        cfg = load_config(root / ".verrun/verrun.toml")
        cfg["strictness"] = {"review": "none"}
        key, _ = intake.register(root, cfg, "Make add return the sum", "bug", "P1", [])
        intake.load_tasks(root, cfg)
        task, models = cfg["tasks"][key], Writers()
        local = root / cfg["verrun"]["local_directory"]

        def load():
            return Workflow(root, cfg, task, State(local / key, task), models, Quality(cfg, root=root, task_id=key))

        flow = load()
        flow.refine()
        planned = flow.planned_calls()
        self.assertEqual([call["stage"] for call in planned], ["tests", "implement"])
        scope = views.approval_summary(flow, "baseline", flow.approval_value("baseline"), calls=planned)
        self.assertIn("you are the only final reviewer", scope)
        self.assertNotIn("reviewed independently", scope)
        self.assertEqual(batch_policy._consent_roles(cfg, flow.pipeline, flow.data, []), ["test_writer", "developer"])
        self.assertTrue(flow.approve("baseline", lambda *_: True))
        flow.grant(planned)
        flow.advance(stop="FINAL_REVIEW")
        self.assertEqual(flow.final_reviews(), 0)
        self.assertEqual(views.roles_for(flow, "FINAL_REVIEW"), [])
        self.assertEqual(batch_policy._next_roles_for_stage(cfg, flow.pipeline, flow.data), [])
        flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertNotIn("final_review", flow.data)
        self.assertNotIn("Final review", views.progress(flow.data, False)[0])
        self.assertNotIn("and reviewed", views.headline(flow.data))
        binding = flow.approval_value("final")
        self.assertIs(binding["final_review_skipped"], True)
        self.assertNotIn("final_review", binding)
        summary = views.approval_summary(flow, "final", binding)
        self.assertIn("No model reviewed", summary)
        self.assertNotIn("passed the build checks and an independent review", summary)
        self.assertFalse(flow.approve("final", lambda *_: False))
        self.assertNotIn("final", flow.data["approvals"])
        with self.assertRaises(Blocked):
            flow.approve("final", lambda *_: True, actor="automatic")
        flow = load()
        self.assertTrue(flow.approve("final", lambda *_: True))
        self.assertEqual(flow.data["approvals"]["final"]["actor"], OWNER)
        self.assertEqual(flow.data["stage"], "COMPLETED")
        self.assertEqual(models.calls, ["refine", "tests", "implement"])
        self.assertEqual(delivery.approved_candidate(flow), flow.candidate_hash())
        self.assertNotIn("Final review approved", (local / key / "SUMMARY.md").read_text())
        self.assertNotIn("Final review", views.progress(flow.data, False)[0])
        flow.data["approvals"]["final"]["actor"] = "automatic"
        with self.assertRaises(Blocked):
            commit.plan(flow)
