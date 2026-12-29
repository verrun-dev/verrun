"""An owner can choose a large scope, a later plan revision and one targeted correction."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import call_budget, main as app, scope_requests
from verrun.core import Blocked, State, load_config
from verrun.intake import load_tasks, register
from verrun.workflow import SCOPE_REVIEW_FILES, LimitReached, Unauthorized, Workflow


class ReviewExtensionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        cfg = load_config(self.root / ".verrun/verrun.toml")
        key, _ = register(self.root, cfg, "Describe the calculator", "docs", "P2", [])
        load_tasks(self.root, cfg)
        task = cfg["tasks"][key]
        state = State(self.root / ".verrun/local" / key, task, "fast")
        self.flow = flow = Workflow(self.root, cfg, task, state, SimpleNamespace(subscription=True), None)
        flow.prepare = Mock()
        flow.data.update(stage="REFINED", baseline={"commit": "base", "fingerprint": "source", "manifest": {}},
                         policy_hash="policy", task_hash="task", refinement={
                             "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
                             "title": task["title"], "paths": [], "findings": [], "test_files": [],
                             "implementation_files": ["README.md"]})
        flow.configure_scope(flow.data["refinement"])
        self.output = StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))

    def green(self, flow, stage):
        self.assertEqual(stage, "green")
        evidence = f"green-evidence-{len(flow.data['gates'])}"
        (flow.state.directory / evidence).mkdir()
        gate = {"gate": "UNITTEST", "passed": True, "tests": 2, "candidate": flow.candidate_hash(),
                "evidence": evidence}
        flow.data["gates"].append(gate)
        return [gate]

    @staticmethod
    def start_call(flow, stage, role, reserved):
        # A reserved reviewer has already passed the group's budget check.
        if not reserved:
            flow.spend([flow.call(stage, role)], defer_start=True)
        call_budget.record_start(flow, stage)

    def blocked(self, security=False):
        flow = self.flow
        if security:
            flow.data["refinement"]["risk"] = "security"
        flow.approve("baseline", lambda *_: True)
        flow.grant([call for call in flow.planned_calls() if call["stage"] == "final-review"])
        limit = flow.cfg["verrun"]["max_correction_iterations"]
        flow.data.update(stage="FINAL_REVIEW", edits={"README.md": "Draft\n"}, corrections=limit,
                         review_corrections=limit, correction_history=[{"round": i + 1} for i in range(limit)])
        self.green(flow, "green")
        flow.data["verified_candidate"] = flow.candidate_hash()
        review = {"verdict": "CHANGES_REQUIRED", "binding": {**flow.binding(diff=True), "stage": "final-review"},
                  "artifact": flow.artifact("review.md", "Check the example.\n"),
                  "findings": [{"severity": "blocking", "text": "Correct the sum.", "edits": ["README.md"],
                                "origin": "missed"}]}
        def assess(stage, role, *, reserved=False, **kwargs):
            self.start_call(flow, stage, role, reserved)
            if security and role == "code_reviewer":
                return {**review, "verdict": "APPROVED", "findings": []}
            return review
        flow.invoke = assess
        with self.assertRaisesRegex(Blocked, "Correction limit reached") as stop:
            flow.implement("FINAL_REVIEW")
        flow.state.move("BLOCKED", str(stop.exception))
        self.assertEqual(flow.data["blocking_review"]["security"], security)
        self.assertEqual(flow.data["blocking_review"]["review"]["findings"], review["findings"])

    def resume(self, *answers, terminal=True):
        self.calls = []

        def make_flow(root, cfg, task, state, args):
            self.flow = flow = Workflow(root, cfg, task, state, SimpleNamespace(subscription=True), None)
            flow.prepare = Mock()

            def invoke(stage, role, *args, reserved=False, **kwargs):
                self.start_call(flow, stage, role, reserved)
                self.calls.append(role)
                if stage == "correct":
                    reason = args[-1]["Gate or review evidence summary"]
                    self.assertIn("Correct the sum.", reason)
                    return {"changes": [{"path": "README.md", "content": "1 + 2 = 3\n"}]}
                self.assertEqual(stage, "final-review")
                prior = [{"id": entry["id"], "status": "resolved", "evidence": "The example now adds up."}
                         for entry in flow.review_round(stage, role).open]
                return {"binding": {**flow.binding(diff=True), "stage": stage}, "verdict": "APPROVED",
                        "previous_findings": prior,
                        "artifact": flow.artifact(f"{role}.md", "Reviewed.\n")}

            flow.invoke = invoke
            flow.quality_run = lambda stage: self.green(flow, stage)
            return flow

        with patch.object(app, "flow_for", side_effect=make_flow), patch.object(app, "mirror"), \
                patch.object(app, "print_stop_block"), patch.object(app, "describe"), \
                patch.object(app, "approval_boundary", return_value=False), \
                patch.object(app, "at_terminal", return_value=terminal), \
                patch.object(app, "terminal_answer", side_effect=answers) as ask:
            code = app.main(["resume", self.flow.task["id"], "--interactive"], self.root)
        self.questions = [question.args[0] for question in ask.call_args_list]
        return code

    def test_final_review_preflight_reserves_only_missing_answers_without_charging(self):
        flow = self.flow
        stage = "final-review"
        contexts = {"security_reviewer": {}, "code_reviewer": {}}
        binding = {**flow.binding(diff=True), "stage": stage}
        for missing in ("code_reviewer", "security_reviewer", None):
            with self.subTest(missing=missing):
                flow.grant([flow.call(stage, missing)] if missing else [])
                flow.call_limit = int(bool(missing))
                flow.ready = Mock()
                flow.saved_call = Mock(side_effect=lambda stage, role, *a, **kw: (None, None, None, role != missing))
                with patch.object(flow, "keep_limit", wraps=flow.keep_limit) as check:
                    reserved = flow.reserve_reviews(stage, binding, contexts)
                self.assertEqual(reserved, {missing} if missing else set())
                self.assertEqual(flow.data["model_calls"]["started"], {})
                if missing:
                    flow.ready.assert_called_once_with(flow.model_for(missing))
                    check.assert_called_once_with(1)
                else:
                    flow.ready.assert_not_called()
                    check.assert_not_called()

    def test_worktree_shows_open_blockers_and_skips_notes_or_stale_reviews(self):
        self.blocked(security=True)
        flow = self.flow
        review = flow.data["blocking_review"]["review"]
        review["findings"].append({"severity": "note", "text": "Only a suggestion"})
        lines = "\n".join(app.views.worktree_lines(flow, self.root / "with spaces"))
        self.assertIn("Correct the sum.", lines)
        self.assertNotIn("Only a suggestion", lines)
        self.assertIn("GREEN", lines)
        self.assertIn("no RED check", lines)
        flow.data["edits"]["README.md"] = "New version\n"
        self.assertNotIn("Correct the sum.", "\n".join(app.views.worktree_lines(flow, self.root)))

    def test_enter_or_no_terminal_keeps_the_verified_candidate_parked(self):
        self.blocked()
        for terminal in (True, False):
            self.assertEqual(self.resume("", terminal=terminal), 1)
            self.assertEqual(len(self.questions), int(terminal))
            self.assertEqual(self.flow.data["stage"], "BLOCKED")
            self.assertEqual(self.flow.data["autonomy"]["person_correction"], [])
            self.assertFalse(self.calls)

    def test_yes_still_requires_the_normal_call_budget(self):
        self.blocked()
        self.assertEqual(self.resume("y", "n"), 1, self.output.getvalue())
        self.assertIn("one extra correction", self.questions[0])
        self.assertIn("[y/N]", self.questions[0])
        self.assertIn("beyond", self.questions[1])
        self.assertEqual(self.flow.data["stage"], "PAUSED")
        self.assertFalse(self.calls)

    def test_security_correction_goes_through_green_and_both_independent_reviews(self):
        self.blocked(security=True)
        self.assertEqual(self.resume("y", "y"), 0, self.output.getvalue())
        self.assertIn("security", self.questions[0])
        self.assertEqual(self.calls, ["documentation", "security_reviewer", "code_reviewer"])
        data = self.flow.data
        self.assertEqual(data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertNotIn("final", data["approvals"])
        self.assertNotIn("blocking_review", data)
        self.assertEqual(len(data["autonomy"]["person_correction"]), 1)
        self.assertEqual(len(data["gates"]), 2)
        self.assertNotEqual(data["gates"][0]["candidate"], data["gates"][1]["candidate"])
        self.assertEqual(data["verified_candidate"], self.flow.candidate_hash())

    def test_changed_candidate_or_missing_green_never_gets_an_offer(self):
        self.blocked()
        flow = self.flow
        ask = Mock()
        flow.data["edits"]["README.md"] = "Other\n"
        with self.assertRaisesRegex(Blocked, "stale"):
            flow.resume_review(ask)
        flow.data["edits"]["README.md"] = "Draft\n"
        flow.data["gates"].clear()
        with self.assertRaisesRegex(Blocked, "GREEN"):
            flow.resume_review(ask)
        ask.assert_not_called()

    def test_the_extra_round_must_fit_and_cannot_be_repeated(self):
        self.blocked()
        flow = self.flow
        flow.call_limit = 1
        with self.assertRaises(LimitReached):
            flow.resume_review(lambda _: True)
        self.assertEqual(flow.data["autonomy"]["person_correction"], [])
        flow.call_limit = 2
        review = flow.data["blocking_review"]["review"]
        for attempt in range(2):
            with self.assertRaisesRegex(Blocked, "Correction limit reached") as stop:
                flow.correction(flow.correction_reason(review), review=True, item=review)
            flow.state.move("BLOCKED", str(stop.exception))
            if not attempt:
                self.assertTrue(flow.resume_review(lambda _: True))
                flow.state.move("GREEN_VERIFICATION", "Writer returned")
                flow.state.move("FINAL_REVIEW", "GREEN passed")
        ask = Mock()
        self.assertIsNone(flow.resume_review(ask))
        ask.assert_not_called()
        self.assertEqual(len(flow.data["autonomy"]["person_correction"]), 1)

    def test_combined_scope_needs_an_owner_at_approval_and_on_reuse(self):
        flow = self.flow
        contract, migration = "src/api.yaml", "db/002.sql"
        flow.cfg["contracts"] = {"openapi": {contract: "authoritative_editable"}}
        flow.cfg["quality"]["migrations"] = [{"locations": ["db"]}]
        # A valid setup allows this test to reach the separate owner-approval rule.
        flow.cfg["quality"]["integration_reports"] = ["build/tests.xml"]
        detail = flow.data["refinement"]
        detail["test_files"] = ["tests/test_api.py"]
        for files in ([contract], [migration], [contract, "other/002.sql"], [contract, migration]):
            detail["implementation_files"] = files
            flow.configure_scope(detail)
            for person in (False, True):
                auto = app.Auto("run --auto", person=person)
                reason = auto.refusal(flow, "baseline", [], None)
                self.assertEqual(bool(reason), not person and len(files) == 2 and migration in files)
        self.assertIn("registered migration", flow.scope_warning())
        request = {"entries": [{"operation": "create_file", "path": migration, "reason": "Upgrade"}],
                   "updates": []}
        self.assertIn("registered migration", scope_requests.question(flow, request, detail))
        with self.assertRaisesRegex(Blocked, "registered migration"):
            flow.approve("baseline", lambda *_: True, actor="automatic")
        with patch.object(app.views, "approval_summary", return_value="Scope"), \
                patch.object(app, "terminal_confirm", return_value=False) as confirm:
            self.assertFalse(app.approval_boundary(flow, auto=app.Auto("run --auto", person=True)))
            self.assertIn("registered migration", confirm.call_args.args[2])
        self.assertNotIn("baseline", flow.data["approvals"])
        self.assertTrue(flow.approve("baseline", lambda *_: True))
        self.assertTrue(flow.has_approval("baseline"))
        flow.data["approvals"]["baseline"]["actor"] = "automatic"
        self.assertFalse(flow.has_approval("baseline"))
        flow.cfg["contracts"]["openapi"][contract] = "read_only_input"
        self.assertIsNone(flow.scope_warning())

    def test_scope_signal_counts_only_distinct_writable_files_and_stops_auto(self):
        flow = self.flow
        flow.task.update(test_files=[f"tests/t{i}.py" for i in range(14)], paths=["src/context.py"])
        self.assertIsNone(flow.scope_warning())
        flow.task["test_files"].append("tests/t14.py")
        with patch.object(app.views, "approval_summary", return_value="Scope"), \
                patch.object(app, "terminal_answer", side_effect=AssertionError("unexpected question")):
            self.assertFalse(app.approval_boundary(flow, auto=app.Auto("run --auto")))
        self.assertIn("Large scope · 16 files", self.output.getvalue())
        self.assertNotIn("baseline", flow.data["approvals"])

    def test_the_automatic_run_names_the_threshold_the_scope_signal_uses(self):
        flow = self.flow
        self.assertIn(f"scope over {SCOPE_REVIEW_FILES} files", app.AUTO_STOPS)
        flow.task.update(test_files=[f"tests/t{i}.py" for i in range(SCOPE_REVIEW_FILES)], paths=[])
        self.assertIn(f"more than {SCOPE_REVIEW_FILES} files", flow.scope_warning())

    def test_revision_two_needs_an_answer_before_the_model_runs(self):
        flow = self.flow
        flow.pipeline = "standard"
        flow.data.update(stage="CHANGES_REQUIRED", plan_revisions=1, consolidation_from="rereview",
                         plan=flow.artifact("plan.md", "First revision\n"))
        flow.data["reviews"]["rereview"] = {
            role: {"binding": {**flow.binding(), "stage": "rereview"}, "verdict": "CHANGES_REQUIRED",
                   "artifact": flow.artifact(f"{role}.md", "Revise the example.\n")}
            for role in flow.review_roles()}
        flow.saved_call = Mock(return_value=(None, None, None, False))
        flow.invoke = Mock(return_value={"artifact": flow.artifact("second.md", "Second revision\n")})
        flow.confirm_revision = app.confirm_revision
        with patch.object(app, "terminal_answer", side_effect=["", "y"]) as ask:
            with self.assertRaisesRegex(Unauthorized, "revision 2"):
                flow.advance(stop="PLAN_READY")
            flow.invoke.assert_not_called()
            self.assertNotIn("orchestrator", flow.data.get("role_providers", {}))
            self.assertEqual(flow.data["plan_revisions"], 1)
            flow.advance(stop="PLAN_READY")
        self.assertIn("3 model calls", ask.call_args.args[0])
        self.assertEqual(flow.data["plan_revisions"], 2)
        self.assertEqual(flow.data["role_providers"]["orchestrator"], [flow.model_for("orchestrator")["provider"]])
        flow.invoke.assert_called_once()
