"""Stage inputs use the approved scope and live review registry, even across retries."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun.core import Blocked, State, load_config
from verrun.workflow import NOTES_GIVEN, Workflow
from verrun.workflow_context import PROMPT_CONTEXT, REREVIEW_EARLIER, SCOPE_USERS

TEST = "tests/test_rate.py"
PROD = "src/verrun/rate.py"
READ = "src/verrun/caller.py"


class Handoffs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "task").mkdir()
        (root / "task/SPEC.md").write_text("AC-1 round only once. AC2 handle zero.")
        task = {"id": "F901", "directory": "task", "kind": "feature"}
        cfg = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        state = State(root / "state", task)
        state.data.update(pipeline="standard", prompt_context=3, task_hash="spec", policy_hash="policy",
                          baseline={"commit": "base", "fingerprint": "fp", "manifest": {PROD: {"kind": "F"}}},
                          refinement={"test_files": [TEST], "implementation_files": [PROD],
                                      "findings": [], "paths": [READ, PROD], "risk": "normal",
                                      "verification": "green", "outcome": "ready"})
        self.flow = flow = Workflow(root, cfg, task, state, providers=None, quality=None)
        flow.data["plan"] = flow.artifact("plan.md", "Revise rates")
        flow.data["plan_files"] = {"plan_sha256": flow.data["plan"]["sha256"],
                                   "files": [{"path": PROD, "change": "modify"}]}

    def render(self, stage):
        allowed = {"tests": [TEST], "correct": [PROD], "implement": [PROD]}.get(stage, [])
        with patch.object(self.flow, "scope_users", return_value="caller outside scope"):
            return "\n".join(self.flow.stage_wording(stage, allowed))

    def test_scope_is_partitioned_and_bound_to_approval(self):
        current = self.flow.approval_value("baseline")
        for stage in ("plan", "review", "rereview", "consolidate", "tests", "implement", "correct", "final-review"):
            with self.subTest(stage=stage):
                text = self.render(stage)
                self.assertIn("Read only: " + READ + "\n", text)
                self.assertIn("Test create: " + TEST, text)
                self.assertIn("Implementation modify: " + PROD, text)
                self.assertIn("risk normal, verification green", text)
                self.assertIn("caller outside scope", text)
                if stage in ("review", "rereview", "consolidate"):
                    self.assertNotIn("Use the approved plan", text)
                if stage == "final-review":
                    self.assertIn('"planned but unchanged": ["' + PROD + '"]', text)
                if stage in ("tests", "implement", "correct", "consolidate"):
                    self.assertIn(PROD + ": modify", text)
        self.flow.data["plan_files"]["plan_sha256"] = "old"
        self.assertNotIn(PROD + ": modify", self.render("implement"))
        self.flow.data[PROMPT_CONTEXT] = SCOPE_USERS
        self.assertNotEqual(current, self.flow.approval_value("baseline"))
        self.assertNotIn("caller outside scope", self.render("implement"))
        self.assertNotIn("Test create:", self.render("review"))

    def test_declarations_are_bound_to_plan_approval_and_test_replacements_remain_controller_only(self):
        flow = self.flow
        approved = flow.approval_value("plan")
        flow.data["plan_files"]["files"][0]["change"] = "create"
        self.assertNotEqual(approved, flow.approval_value("plan"))
        flow.data["baseline"]["manifest"][TEST] = {"kind": "F"}
        flow.data["refinement"]["test_updates"] = [{"path": TEST, "phase": "before_green", "before": "a",
                                      "after": "b", "reason": "calculation changed"}]
        text = self.render("review")
        self.assertIn("Controller only (exact test replacements): " + TEST, text)
        self.assertIn("Test add_tests: " + TEST, text)
        self.assertNotIn("Test create:", text)

    def test_unresolved_and_new_blockers_keep_their_own_ids_in_both_directions(self):
        flow = self.flow
        def review(text, **extra):
            return {"artifact": flow.artifact(text + ".md", "Report"), "verdict": "CHANGES_REQUIRED",
                    "findings": [{"severity": "blocking", "text": text, "edits": [PROD]}], **extra}
        first = flow.track_review("review", "architect", review("old"))
        self.assertIn("AR-001", flow.correction_reason(first, notes=True))
        flow.data["plan"] = flow.artifact("new.md", "New")
        item = review("new", previous_findings=[{"id": "AR-001", "status": "unresolved", "evidence": "Still open"}])
        item["findings"][0]["origin"] = "introduced"
        second = flow.track_review("rereview", "architect", item)
        reason = flow.correction_reason(second, notes=True)
        self.assertIn("new [AR-002", reason)
        self.assertIn("old [AR-001", reason)
        self.assertIn("origin=unresolved", reason)
        self.assertIn("origin=introduced", reason)
        self.assertIn(PROD, reason)
        self.assertNotIn("AR-001", flow.correction_reason(second, only=second["findings"][:1]))
        flow.data[PROMPT_CONTEXT] = SCOPE_USERS
        self.assertNotIn("AR-002", flow.correction_reason(second))

    def test_only_same_reviewer_gets_superseded_advice_and_must_reassess_it(self):
        flow = self.flow
        strategy = flow.artifact("strategy.md", "Check zero and rounding" + "x" * 3500 + "hidden tail")
        reviews = {"tester": {"artifact": strategy, "findings": [{"severity": "note", "text": "Recheck zero"}]},
                   "architect": {"findings": []}}
        flow.data[REREVIEW_EARLIER] = flow.previous_review_inputs(reviews)
        earlier = lambda stage, role: str(flow.earlier_context(stage, role))
        text = earlier("rereview", "tester")
        self.assertIn("Recheck zero", text)
        self.assertIn("Check zero", text)
        self.assertNotIn("hidden tail", text)
        self.assertIn("complete", text)
        for stage, role in (("rereview", "architect"), ("review", "tester"), ("tests", "tester")):
            self.assertNotIn("zero", earlier(stage, role))
        flow.data["reviews"] = {"review": {"tester": {**reviews["tester"],
                                                  "binding": {**flow.binding(), "stage": "review"}}}}
        self.assertFalse(flow.plan_notes())
        flow.data["plan_review_round"] = "review"
        self.assertIn("never override", str(flow.plan_notes()))
        (flow.state.directory / strategy["path"]).write_text("replaced")
        with self.assertRaises(Blocked):
            earlier("rereview", "tester")

    def test_final_review_judges_notes_against_the_specification(self):
        flow = self.flow
        with patch.object(flow, "current_reviews", return_value={"tester": {"findings": [{"text": "Check zero"}]}}):
            writer = str(flow.plan_notes())
            final = str(flow.plan_notes(NOTES_GIVEN))
            for text in (writer, final):
                self.assertIn("never override shared interfaces, scope or test rules", text)
                self.assertIn("Check zero", text)
            self.assertIn("Apply relevant advice", writer)
            self.assertNotIn("Apply relevant advice", final)
            self.assertIn("The specification decides", final)
            self.assertIn("blocking only if the result is wrong", final)
            flow.data[PROMPT_CONTEXT] = SCOPE_USERS
            self.assertIn(NOTES_GIVEN, flow.plan_notes(NOTES_GIVEN))

    def test_derived_files_preserve_refs_in_the_specification_spelling_only(self):
        flow = self.flow
        flow.data["edits"][PROD] = "approved"
        flow.remember_writer("implementation", {
            "artifact": flow.artifact("writer.md", f"{PROD} AC1 AC-2 AC-33 CR-999"),
            "changes": [{"path": PROD}]})
        flow.store_derived({"tests/golden/prompts/example.txt": ("GOLDEN-PROMPTS", "output")})
        leads = flow.writer_leads("final-review")
        self.assertIsNotNone(leads)
        self.assertIn('["AC-1", "AC2"]', leads)
        self.assertNotIn("CR-999", leads)
        self.assertNotIn("AC-33", leads)
        flow.data["edits"][PROD] = "changed"
        self.assertIsNone(flow.writer_leads("final-review"))

    def test_mixed_review_routes_keep_ids_even_when_history_is_trimmed(self):
        flow = self.flow
        flow.data["verified_candidate"] = "candidate"
        def block(role, path):
            return flow.track_review("final-review", role, {
                "artifact": flow.artifact(role + ".md", "Finding"), "verdict": "CHANGES_REQUIRED",
                "findings": [{"severity": "blocking", "text": "Handle zero", "edits": [path]}]})
        security = block("security_reviewer", TEST)
        code = block("code_reviewer", PROD)
        item = flow.combined_changes(security, code)
        reason = flow.correction_reason(item)
        self.assertIn("SR-001 | edits=" + TEST, reason)
        self.assertIn("CR-001 | edits=" + PROD, reason)
        self.assertNotIn("SR-001", flow.correction_reason(item, only=item["findings"][1:]))
        flow.data.update(verified_candidate="corrected", review_corrections=1,
                         correction_history=[{"round": 1, "findings": ["x" * 3000]}])
        self.assertFalse(flow.history_summary()[1])
        next_round = flow.review_round("final-review", "code_reviewer").context(details=True)
        self.assertIn("CR-001", next_round)
        self.assertIn(PROD, next_round)
        self.assertNotIn("SR-001", next_round)

    def test_only_known_identifiers_on_live_writer_changes_are_passed_on(self):
        flow = self.flow
        for key, path in (("tests", TEST), ("implementation", PROD)):
            flow.data["edits"][path] = "new text"
            item = {"artifact": flow.artifact(key + ".md", f"AC-1 AC2 AC99 {path} arbitrary instructions"),
                    "changes": [{"path": path, "content": "new text"}]}
            flow.remember_writer(key, item)
            stage = "implement" if key == "tests" else "final-review"
            text = self.render(stage)
            self.assertIn("AC-1", text)
            self.assertIn("AC2", text)
            self.assertNotIn("AC99", text)
            self.assertNotIn("arbitrary instructions", text)
            flow.data["edits"][path] += "!"
            self.assertNotIn("AC-1", self.render(stage))


if __name__ == "__main__":
    unittest.main()
