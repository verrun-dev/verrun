"""One rule decides which reviewers the next plan or final review calls, and the queue preview checks them all.

Counterexample from 42afbbd (CARBON-FUNN 1): with `risk=security`, the security reviewer on Claude, every other
role on Codex, subscription confirmed and Claude not authorized, `run-all --dry-run --json` reported
`execution_ready: true` with no blocker for PLAN_REVIEW and FINAL_REVIEW, because the queue kept its own role
list without the security reviewer.

Synthetic, in memory: settings from the engine defaults, no repository, no provider, no build and no model call.
"""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import core, rules, views
from verrun.cli_commands import batch_queue
from verrun.workflow import Workflow
from verrun.workflow_steps import model_roles

FAR_FUTURE = 4102444800  # 2100-01-01, a quota reset that has not happened yet
NOW = 1798000000


def settings(*, claude_authorized=False, subscription_confirmed=True):
    """Engine defaults: security reviewer on Claude, the other reviewers on the developer's provider (Codex)."""
    cfg = tomllib.loads(core.SETTINGS.read_text())
    cfg["verrun"].update(subscription_confirmed=subscription_confirmed, claude_authorized=claude_authorized)
    cfg["quality"] = {}
    cfg["pipelines"]["standard"]["assign"] = {}
    for role in ("code_reviewer", "architect", "tester"):
        cfg["roles"][role].update(provider=cfg["roles"]["developer"]["provider"],
                                  model=cfg["roles"]["developer"]["model"])
    assert core.profile(cfg, "security_reviewer")["provider"] == "claude"
    assert core.profile(cfg, "code_reviewer")["provider"] != "claude"
    return cfg


def preview(cfg, data, local, *, now=NOW):
    task = {"id": "F001", "kind": "feature", "priority": "P2", "dependencies": []}
    return batch_queue.inspect_queue(
        local.parent.parent, cfg, local, tasks={"F001": task}, priority=None, pipeline="standard", isolated=True,
        args=SimpleNamespace(), state_reader=lambda _: SimpleNamespace(data=data), unattended_available=True,
        now_epoch=now)


def task_data(stage, risk, **more):
    return {"stage": stage, "pipeline": "standard", "refinement": {"risk": risk, "outcome": "ready"}, **more}


def view_flow(data, cfg):
    """A flow as views.roles_for reads it, wired to the engine's own security and reviewer rules."""
    flow = SimpleNamespace(data=data, cfg=cfg, pipeline="standard")
    flow.security_review = lambda: rules.Rules.security_review(flow)
    flow.review_roles = lambda: Workflow.review_roles(flow)
    flow.planned = lambda: rules.Rules.planned(flow)
    return flow


class SecurityRoleQueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name) / "synthetic/.verrun/local"
        self.local.mkdir(parents=True)

    def quota_out(self, provider):
        """A recorded quota refusal for `provider` in another task of the checkout, reset far in the future."""
        run = self.local / "F900" / f"final-review-x-{provider}"
        run.mkdir(parents=True)
        (run / "result.json").write_text(json.dumps({
            "stage": "final-review", "provider": provider, "unfinished": False, "failure_kind": "quota",
            "finished_at": "2026-12-26T17:00:00Z",
            "quota": {"status": "rejected", "observed_at": "2026-12-26T17:00:00Z", "resets_at": FAR_FUTURE}}))

    def entry(self, doc):
        task, = doc["tasks"]
        return task

    def test_counterexample_security_reviewer_without_claude_consent_is_not_ready(self):
        cfg = settings()
        for stage in ("PLAN_REVIEW", "PLAN_READY", "FINAL_REVIEW"):
            for risk in ("security", "deep"):
                with self.subTest(stage=stage, risk=risk):
                    doc = preview(cfg, task_data(stage, risk), self.local)
                    self.assertFalse(doc["execution_ready"])
                    self.assertEqual(doc["execution_blockers"], ["claude_authorization_required"])
                    self.assertIn("security_reviewer", self.entry(doc)["next_roles"])
                    self.assertEqual(self.entry(doc)["role_blockers"],
                                     [{"role": "security_reviewer", "reasons": ["claude_authorization_required"]}])

    def test_low_risk_plan_and_final_review_stay_ready_without_claude(self):
        cfg = settings()
        for stage, roles in (("PLAN_REVIEW", ["architect", "tester"]), ("FINAL_REVIEW", ["code_reviewer"])):
            with self.subTest(stage=stage):
                doc = preview(cfg, task_data(stage, "low"), self.local)
                self.assertTrue(doc["execution_ready"], doc["execution_blockers"])
                self.assertEqual((self.entry(doc)["next_roles"], self.entry(doc)["role_blockers"]), (roles, []))

    def test_empty_claude_quota_blocks_only_where_the_security_reviewer_is_called(self):
        cfg = settings(claude_authorized=True)
        self.quota_out("claude")
        for stage in ("PLAN_REVIEW", "FINAL_REVIEW"):
            with self.subTest(stage=stage, risk="security"):
                doc = preview(cfg, task_data(stage, "security"), self.local)
                self.assertFalse(doc["execution_ready"])
                self.assertEqual(doc["execution_blockers"], ["provider_quota_exhausted"])
                self.assertEqual(self.entry(doc)["role_blockers"],
                                 [{"role": "security_reviewer", "reasons": ["provider_quota_exhausted"]}])
            with self.subTest(stage=stage, risk="low"):
                self.assertTrue(preview(cfg, task_data(stage, "low"), self.local)["execution_ready"])
        # The same refusal once its reset has passed blocks nothing.
        self.assertTrue(preview(cfg, task_data("FINAL_REVIEW", "security"), self.local,
                                now=FAR_FUTURE + 1)["execution_ready"])

    def test_an_approved_security_review_of_this_candidate_is_not_asked_again(self):
        cfg = settings()
        approved = {"verdict": "APPROVED", "binding": {"diff_hash": "c1", "stage": "final-review"}, "artifact": {}}
        data = task_data("FINAL_REVIEW", "security", verified_candidate="c1", security_final_review=approved)
        doc = preview(cfg, data, self.local)
        self.assertTrue(doc["execution_ready"], doc["execution_blockers"])
        self.assertEqual(self.entry(doc)["next_roles"], ["code_reviewer"])
        # A saved review of another candidate, or one that did not approve, is not done: the engine stops on it.
        for name, saved, candidate in (("other candidate", approved, "c2"),
                                       ("not approved", {**approved, "verdict": "CHANGES_REQUIRED"}, "c1")):
            with self.subTest(name):
                stale = task_data("FINAL_REVIEW", "security", verified_candidate=candidate,
                                  security_final_review=saved)
                doc = preview(cfg, stale, self.local)
                self.assertFalse(doc["execution_ready"])
                self.assertIn("security_review_stale", doc["execution_blockers"])
                self.assertIn("claude_authorization_required", doc["execution_blockers"])

    def test_an_unknown_model_assignment_is_never_ready(self):
        cfg = settings(claude_authorized=True)
        cfg["roles"]["security_reviewer"]["provider"] = "nowhere"
        doc = preview(cfg, task_data("FINAL_REVIEW", "security"), self.local)
        self.assertFalse(doc["execution_ready"])
        self.assertEqual(self.entry(doc)["role_blockers"],
                         [{"role": "security_reviewer", "reasons": ["model_assignment_unknown"]}])

    def test_a_provider_chosen_for_the_task_moves_every_reviewer(self):
        cfg = settings()
        data = task_data("FINAL_REVIEW", "low", provider_override={"provider": "claude", "model": None})
        doc = preview(cfg, data, self.local)
        self.assertEqual(self.entry(doc)["role_blockers"],
                         [{"role": "code_reviewer", "reasons": ["claude_authorization_required"]}])

    def test_the_preview_changes_no_consent_limit_or_state(self):
        cfg = settings()
        data = task_data("FINAL_REVIEW", "security", autonomy={"limit": 9})
        before_cfg, before_data = deepcopy(cfg), deepcopy(data)
        preview(cfg, data, self.local)
        self.assertEqual((cfg, data), (before_cfg, before_data))
        self.assertEqual(sorted(p.name for p in self.local.iterdir()), [])

    def test_workflow_status_and_queue_share_one_role_rule(self):
        cfg = settings()
        stages = ("BACKLOG", "REFINED", "PLANNING", "PLAN_READY", "PLAN_REVIEW", "CHANGES_REQUIRED",
                  "TEST_IMPLEMENTATION", "IMPLEMENTATION", "GREEN_VERIFICATION", "FINAL_REVIEW")
        for stage in stages:
            for risk in ("low", "normal", "security", "deep"):
                for saved in (None, {"verdict": "APPROVED", "binding": {"diff_hash": "c1"}}):
                    data = task_data(stage, risk, verified_candidate="c1",
                                     **({"security_final_review": saved} if saved else {}))
                    with self.subTest(stage=stage, risk=risk, saved=bool(saved)):
                        shown = views.roles_for(view_flow(data, cfg), stage)
                        queued = batch_queue._next_roles_for_stage(cfg, "standard", data)
                        rule = model_roles.next_roles(stage, planned=True,
                                                      security=risk in {"security", "deep"},
                                                      security_approved=bool(saved))
                        self.assertEqual(shown, rule)
                        self.assertEqual(queued, rule)
                        if stage in model_roles.PLAN_REVIEW_STAGES:
                            self.assertEqual(Workflow.review_roles(view_flow(data, cfg)), rule)

    def test_the_rule_imports_nothing_from_the_engine(self):
        code = (f"import json, sys; sys.path.insert(0, {str(SRC)!r}); import verrun.workflow_steps.model_roles; "
                "print(json.dumps(sorted(k for k in sys.modules if k.startswith('verrun'))))")
        loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], text=True))
        self.assertEqual(loaded, ["verrun", "verrun.workflow_steps", "verrun.workflow_steps.model_roles"])


if __name__ == "__main__":
    unittest.main()
