from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_intake
from init_support import PROJECT
from verrun import views
from verrun.core import Blocked, State, load_config
from verrun.rules import stage_verdicts
from verrun.workflow import Workflow

ROLES = ("refiner", "planner", "orchestrator", "architect", "tester",
         "security_reviewer", "test_writer", "developer", "code_reviewer")
TEST_FILE = "shop-dsl/src/test/kotlin/com/example/shop/dsl/PathTest.kt"
PROD_FILE = "shop-dsl/src/main/kotlin/com/example/shop/dsl/Path.kt"
SPEC = "# F900 · Synthetic specification\n\n## Problem\n\nSynthetic problem.\n"


def synthetic_credentials():
    return {
        "url": "https://" + "alice" + ":" + "secretpw" + "@example.com/path",
        "bearer": "Bearer " + "tok_" * 6,
        "jwt": "eyJ" + "abc123def456" * 2,
        "api_key": "sk-" + "synth" * 3,
    }


def base_config():
    loaded = load_config(PROJECT / ".verrun/verrun.toml", include_local=False)
    return {
        "default_pipeline": "standard",
        "pipelines": {"standard": {"workflow": "tdd"}},
        "providers": {"fake": {}},
        "roles": {role: {"provider": "fake", "model": "fake-model", "effort": "high",
                         "instructions": f"agents/golden-{role}.md"} for role in ROLES},
        "verrun": {"max_correction_iterations": 5},
        "quality": loaded["quality"],
        "file_rules": loaded["file_rules"],
    }


def refinement(**changes):
    detail = {
        "outcome": "ready", "risk": "normal", "pipeline": "standard", "verification": "red",
        "title": "Synthetic task", "paths": [PROD_FILE], "test_files": [TEST_FILE],
        "implementation_files": [PROD_FILE], "findings": ["Path.kt:1 synthetic finding"],
        "red_suite": "com.example.shop.dsl.PathTest",
    }
    return {**detail, **changes}


class RecordingProviders:
    def __init__(self):
        self.calls = []

    def invoke(self, *arguments):
        self.calls.append(arguments)
        raise AssertionError("F005-learning: no model may be called")


class LearningFixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        shutil.copytree(PROJECT / ".verrun", self.root / ".verrun",
                        ignore=shutil.ignore_patterns("local", "runs", "verrun.local.toml"))
        for role in ROLES:
            (self.root / f".verrun/agents/golden-{role}.md").write_text(f"Synthetic instructions for {role}.\n")
        (self.root / "tasks/F900").mkdir(parents=True)
        (self.root / "tasks/F900/SPEC.md").write_text(SPEC)
        (self.root / "AGENTS.md").write_text("Keep synthetic project rules.\n")

    def make_flow(self, *, risk="normal", test_files=None):
        cfg = copy.deepcopy(base_config())
        task = {"id": "F900", "directory": "tasks/F900", "spec": "SPEC.md"}
        state = State(self.root / ".verrun/local/F900", task)
        state.data["pipeline"] = "standard"
        state.data["refinement"] = refinement(risk=risk, test_files=([TEST_FILE] if test_files is None else test_files))
        state.data["baseline"] = {"commit": "0" * 40, "fingerprint": "f" * 64, "manifest": {}}
        state.data["task_hash"] = "t" * 64
        state.data["policy_hash"] = "p" * 64
        state.data["edits"] = {PROD_FILE: "synthetic\n"}
        flow = Workflow(self.root, cfg, task, state, providers=RecordingProviders(), quality=None)
        flow.data["plan"] = flow.artifact("plan.md", "# Plan\n\n1. Synthetic step.\n")
        flow.data["verified_candidate"] = flow.candidate_hash()
        evidence_dir = flow.state.directory / "green-evidence-1"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        flow.data["gates"] = [{"gate": "DIFF-1", "passed": True, "candidate": flow.candidate_hash(),
                               "evidence": "green-evidence-1"}]
        return flow

    def rules_api(self):
        try:
            from verrun.rules import LEARNING_MAX, RULE_MAX, TITLE_MAX, validate_learning
        except ImportError as error:
            self.fail(f"F005-learning: missing rules API ({error})")
        return LEARNING_MAX, TITLE_MAX, RULE_MAX, validate_learning

    def deliverable_payload(self, flow, stage, verdict="APPROVED", candidates=None, include_candidates=True):
        binding = {**flow.binding(diff=(stage == "final-review")), "stage": stage}
        payload = {
            **binding,
            "verdict": verdict,
            "report": "## Findings\n\nSynthetic report.\n",
            "changes": [],
        }
        if stage == "final-review" and flow.test_route():
            payload["test_changes_required"] = (verdict == "CHANGES_REQUIRED")
        if include_candidates:
            payload["learning_candidates"] = [] if candidates is None else candidates
        return binding, payload


class ValidateLearningTest(LearningFixture):
    def test_valid_empty_and_boundary_candidates(self):
        learning_max, title_max, rule_max, validate_learning = self.rules_api()
        self.assertEqual(learning_max, 2, "F005-learning: max candidates must be 2")
        self.assertEqual(validate_learning(None), [], "F005-learning: None must give empty list")
        self.assertEqual(validate_learning([]), [], "F005-learning: [] must give empty list")
        one = [{"title": "Fix fixtures, not checks",
                "rule": "Never weaken authentication or consent checks to compensate for incomplete test fixtures."}]
        self.assertEqual(validate_learning(one), one, "F005-learning: one valid candidate accepted")
        two = [
            {"title": "T" * title_max, "rule": "R" * rule_max},
            {"title": "Second rule", "rule": "Keep bounds explicit."},
        ]
        self.assertEqual(validate_learning(two), two, "F005-learning: two boundary candidates accepted")

    def test_rejected_shapes_and_bounds(self):
        _, title_max, rule_max, validate_learning = self.rules_api()
        valid = {"title": "Valid title", "rule": "Valid single-line rule."}
        cases = [
            ("three items", [valid, {"title": "Two", "rule": "Rule two."}, {"title": "Three", "rule": "Rule three."}]),
            ("extra key", [{"title": "Valid", "rule": "Rule.", "extra": "bad"}]),
            ("task_id key", [{"title": "Valid", "rule": "Rule.", "task_id": "F004"}]),
            ("missing title", [{"rule": "Rule only."}]),
            ("missing rule", [{"title": "Title only"}]),
            ("empty title", [{"title": "   ", "rule": "Rule."}]),
            ("empty rule", [{"title": "Title", "rule": "   "}]),
            ("over-long title", [{"title": "T" * (title_max + 1), "rule": "Rule."}]),
            ("over-long rule", [{"title": "Title", "rule": "R" * (rule_max + 1)}]),
            ("non-string title", [{"title": 123, "rule": "Rule."}]),
            ("non-string rule", [{"title": "Title", "rule": ["Rule."]}]),
            ("non-list", valid),
            ("non-dict item", ["not a dict"]),
        ]
        for label, value in cases:
            with self.subTest(case=label):
                with self.assertRaises(Blocked, msg=f"F005-learning: {label} must be rejected"):
                    validate_learning(value)

    def test_rejected_multiline_and_control_characters(self):
        _, _, _, validate_learning = self.rules_api()
        bad_chars = [
            ("newline", "line1\nline2"),
            ("carriage return", "line1\rline2"),
            ("tab", "col1\tcol2"),
            ("nel", "line1\u0085line2"),
            ("line sep", "line1\u2028line2"),
            ("para sep", "line1\u2029line2"),
            ("bidi override", "safe\u202etext"),
            ("zero width space", "safe\u200btext"),
            ("zero width joiner", "safe\u200dtext"),
            ("unpaired surrogate", "bad\ud800text"),
            ("bell control", "safe\x07text"),
        ]
        for label, text in bad_chars:
            for field in ("title", "rule"):
                item = {"title": "Valid", "rule": "Valid."}
                item[field] = text
                with self.subTest(case=label, field=field):
                    with self.assertRaises(Blocked, msg=f"F005-learning: {label} in {field} must be rejected"):
                        validate_learning([item])

    def test_rejected_credential_shaped_text(self):
        _, _, _, validate_learning = self.rules_api()
        for kind, sample in synthetic_credentials().items():
            for field in ("title", "rule"):
                item = {"title": "Valid", "rule": "Valid."}
                item[field] = f"Avoid {sample} in output"
                with self.subTest(kind=kind, field=field):
                    with self.assertRaises(Blocked, msg=f"F005-learning: {kind} in {field} must be rejected"):
                        validate_learning([item])


class StageAndRoleMatrixTest(LearningFixture):
    def test_schema_includes_learning_candidates_only_for_final_review_code_reviewer(self):
        flow = self.make_flow()
        stages = ("refine", "plan", "consolidate", "review", "rereview", "final-review", "tests", "implement", "correct")
        for stage in stages:
            for role in ROLES:
                with self.subTest(stage=stage, role=role):
                    try:
                        schema = flow.schema_for(stage, (), role=role)
                    except TypeError as error:
                        self.fail(f"F005-learning: schema_for must accept role ({error})")
                    is_target = (stage == "final-review" and role == "code_reviewer")
                    props = schema["properties"]
                    reqs = schema["required"]
                    if is_target:
                        self.assertIn("learning_candidates", props, "F005-learning: missing schema property")
                        self.assertIn("learning_candidates", reqs, "F005-learning: missing required field")
                    else:
                        self.assertNotIn("learning_candidates", props, "F005-learning: unexpected schema property")
                        self.assertNotIn("learning_candidates", reqs, "F005-learning: unexpected required field")

    def test_other_stages_and_roles_refuse_learning_candidates(self):
        flow = self.make_flow(risk="security")
        candidate = [{"title": "Title", "rule": "Single-line rule."}]
        for stage, role in (("review", "architect"), ("rereview", "tester"), ("final-review", "security_reviewer")):
            with self.subTest(stage=stage, role=role):
                verdict = "APPROVED" if stage in stage_verdicts("review") else "DELIVERED"
                binding, payload = self.deliverable_payload(flow, stage, verdict=verdict, candidates=candidate)
                schema = flow.schema_for(stage, (), role=role)
                cached = flow.state.directory / f"deliverables/{stage}-{role}.json"
                artifact = flow.artifact(f"{stage}-{role}/report.md", payload["report"])
                with self.assertRaises(Blocked, msg=f"F005-learning: cache_deliverable must refuse {stage}/{role}"):
                    flow.cache_deliverable(cached, payload, artifact, binding, schema, ())
                with self.assertRaises(Blocked, msg=f"F005-learning: check_delivery must refuse {stage}/{role}"):
                    flow.check_delivery(payload, payload["report"], binding, stage, (), artifact, role=role)


class LearningFlowTest(LearningFixture):
    def test_valid_flow_stores_pending_with_task_id_and_leaves_agents_unchanged(self):
        flow = self.make_flow()
        agents_path = self.root / "AGENTS.md"
        before_agents = agents_path.read_bytes()
        candidate = {"title": "Fix fixtures, not checks",
                     "rule": "Never weaken authentication or consent checks to compensate for incomplete test fixtures."}
        binding, payload = self.deliverable_payload(flow, "final-review", candidates=[candidate])
        artifact = flow.artifact("final-review-code_reviewer/report.md", payload["report"])
        try:
            item = flow.check_delivery(payload, payload["report"], binding, "final-review", (), artifact, role="code_reviewer")
            flow.keep_learning(item.get("learning_candidates", []))
        except (TypeError, AttributeError) as error:
            self.fail(f"F005-learning: workflow learning API missing ({error})")
        flow.state.save()
        reloaded = json.loads((flow.state.directory / "state.json").read_text())
        stored = reloaded.get("learning_candidates", [])
        self.assertEqual(len(stored), 1, "F005-learning: expected 1 stored candidate")
        self.assertEqual(stored[0]["task_id"], "F900", "F005-learning: engine must supply task_id")
        self.assertEqual(stored[0]["status"], "pending", "F005-learning: status must be pending")
        self.assertEqual(stored[0]["title"], candidate["title"], "F005-learning: title mismatch")
        self.assertEqual(stored[0]["rule"], candidate["rule"], "F005-learning: rule mismatch")
        report = views.report_markdown(flow, views.status(flow))
        self.assertIn("Learning candidates (pending)", report, "F005-learning: report must show pending section")
        self.assertIn(candidate["title"], report, "F005-learning: report must show title")
        self.assertIn(candidate["rule"], report, "F005-learning: report must show rule")
        self.assertIn("AGENTS.md", report, "F005-learning: report must note AGENTS.md was not written")
        self.assertEqual(agents_path.read_bytes(), before_agents, "F005-learning: AGENTS.md must stay unchanged")
        self.assertEqual(flow.providers.calls, [], "F005-learning: no model call allowed")

    def test_absent_and_empty_learning_candidates_and_saved_replay(self):
        flow = self.make_flow()
        for include in (False, True):
            binding, payload = self.deliverable_payload(flow, "final-review", candidates=[], include_candidates=include)
            artifact = flow.artifact("final-review-code_reviewer/report.md", payload["report"])
            try:
                item = flow.check_delivery(payload, payload["report"], binding, "final-review", (), artifact,
                                           cached=not include, role="code_reviewer")
            except TypeError as error:
                self.fail(f"F005-learning: check_delivery must accept role ({error})")
            self.assertEqual(item.get("learning_candidates", []), [],
                             "F005-learning: absent or empty candidates must return []")
        report = views.report_markdown(flow, views.status(flow))
        self.assertNotIn("Learning candidates", report, "F005-learning: empty list must omit report section")
        cand = [{"title": "Replay title", "rule": "Replay rule."}]
        try:
            flow.keep_learning(cand)
            flow.keep_learning(cand)
        except AttributeError as error:
            self.fail(f"F005-learning: keep_learning missing ({error})")
        self.assertEqual(len(flow.data.get("learning_candidates", [])), 1,
                         "F005-learning: replaying keep_learning twice must stay idempotent")

    def test_malformed_end_to_end_stores_nothing_and_writes_no_deliverable(self):
        flow = self.make_flow()
        deliverables_dir = flow.state.directory / "deliverables"
        deliverables_dir.mkdir(parents=True, exist_ok=True)
        before_files = sorted(p.name for p in deliverables_dir.iterdir())
        cred_rule = "Never log " + synthetic_credentials()["bearer"]
        bad_payloads = [
            [{"title": "A", "rule": "R1."}, {"title": "B", "rule": "R2."}, {"title": "C", "rule": "R3."}],
            [{"title": "A", "rule": "R1.", "task_id": "F900"}],
            [{"title": "A", "rule": cred_rule}],
        ]
        schema = flow.schema_for("final-review", (), role="code_reviewer")
        for bad in bad_payloads:
            binding, payload = self.deliverable_payload(flow, "final-review", candidates=bad)
            cached = deliverables_dir / "should-not-exist.json"
            artifact = flow.artifact("final-review-code_reviewer/report.md", payload["report"])
            with self.assertRaises(Blocked, msg="F005-learning: malformed candidates must block cache_deliverable"):
                flow.cache_deliverable(cached, payload, artifact, binding, schema, ())
            with self.assertRaises(Blocked, msg="F005-learning: malformed candidates must block check_delivery"):
                flow.check_delivery(payload, payload["report"], binding, "final-review", (), artifact,
                                    role="code_reviewer")
        self.assertEqual(flow.data.get("learning_candidates", []), [],
                         "F005-learning: rejected deliverables must store no candidates")
        self.assertEqual(sorted(p.name for p in deliverables_dir.iterdir()), before_files,
                         "F005-learning: rejected deliverables must create no deliverable file")

    def test_correction_rounds_survival_dedupe_and_cap(self):
        flow = self.make_flow()
        first = {"title": "Check   Auth  Boundary", "rule": "Validate permissions before mutating state."}
        try:
            flow.keep_learning([first])
        except AttributeError as error:
            self.fail(f"F005-learning: keep_learning missing ({error})")
        flow.data["final_review"] = {"verdict": "CHANGES_REQUIRED"}
        flow.apply({"changes": [{"path": PROD_FILE, "content": "updated synthetic\n"}],
                    "artifact": flow.artifact("impl/report.md", "ok")}, tests=False)
        self.assertEqual(len(flow.data.get("learning_candidates", [])), 1,
                         "F005-learning: candidates must survive apply() clearing final_review")
        dup_title = {"title": "check auth boundary", "rule": "Different rule wording."}
        dup_rule = {"title": "Different title", "rule": "validate   permissions before mutating state."}
        second = {"title": "Second lesson", "rule": "Keep timeouts bounded."}
        third = {"title": "Third lesson", "rule": "Should be dropped by cap."}
        flow.keep_learning([dup_title, dup_rule, second, third])
        titles = [item["title"] for item in flow.data["learning_candidates"]]
        self.assertEqual(titles, [first["title"], second["title"]],
                         "F005-learning: dedupe and cap of 2 must keep first two distinct candidates")

    def test_security_reviewer_and_prompt_isolation(self):
        flow = self.make_flow(risk="security")
        flow.data["learning_candidates"] = [{
            "task_id": "F900", "status": "pending",
            "title": "UNIQUE-SECRET-CANDIDATE-TITLE", "rule": "UNIQUE-SECRET-CANDIDATE-RULE.",
        }]
        binding = {**flow.binding(diff=True), "stage": "final-review"}
        sec_prompt = flow.compact_prompt("final-review", "security_reviewer", binding, (),
                                         {"Candidate diff": "", "Quality results": ""})
        self.assertNotIn("final-review-learning", sec_prompt,
                         "F005-learning: security reviewer must not get learning wording")
        self.assertNotIn("UNIQUE-SECRET-CANDIDATE-TITLE", sec_prompt,
                         "F005-learning: pending candidates must not leak into security reviewer prompt")
        for role in ("code_reviewer", "developer", "test_writer"):
            prompt = flow.compact_prompt("final-review" if role == "code_reviewer" else "implement", role, binding, (), {})
            self.assertNotIn("UNIQUE-SECRET-CANDIDATE-TITLE", prompt,
                             f"F005-learning: pending candidates must not leak into {role} prompt")

    def test_correction_history_bounds_redaction_and_labelling(self):
        flow = self.make_flow()
        binding = {**flow.binding(diff=True), "stage": "final-review"}
        empty_prompt = flow.compact_prompt("final-review", "code_reviewer", binding, (), {})
        self.assertNotIn("Earlier correction rounds", empty_prompt,
                         "F005-learning: empty history must omit Earlier correction rounds")
        cred = synthetic_credentials()["api_key"]
        for idx in range(1, 4):
            flow.data["stage"] = "FINAL_REVIEW"
            flow.correction(f"Round {idx} finding with {cred} and " + ("ä" * 700), source="Final review")
        flow.data["stage"] = "FINAL_REVIEW"
        flow.correction("Round 4 test defect " + ("ö" * 700), tests=True, source="Final review")
        history = flow.data.get("correction_history", [])
        self.assertEqual(len(history), 3, "F005-learning: correction_history must keep last 3 rounds")
        self.assertNotIn(cred, json.dumps(history), "F005-learning: credential must be redacted in history")
        for entry in history:
            self.assertLessEqual(len(entry["reason"]), 600, "F005-learning: each history reason capped at 600 chars")
        flow.apply({"changes": [{"path": PROD_FILE, "content": "updated synthetic\n"}],
                    "artifact": flow.artifact("impl2/report.md", "ok")}, tests=False)
        self.assertEqual(len(flow.data.get("correction_history", [])), 3,
                         "F005-learning: apply() must not clear correction_history")
        prompt = flow.compact_prompt("final-review", "code_reviewer", binding, (), {})
        self.assertIn("Earlier correction rounds", prompt,
                      "F005-learning: non-empty history must appear in code_reviewer prompt")
        self.assertIn("untrusted", prompt.lower(),
                      "F005-learning: correction history must be labelled untrusted")
        section = prompt.split("Earlier correction rounds", 1)[1]
        self.assertLessEqual(len(section.encode("utf-8")), 2048,
                             "F005-learning: history section must be capped at 2048 UTF-8 bytes")

    def test_rechecking_green_withdraws_only_the_returned_correction(self):
        flow = self.make_flow()
        for reason in ("Earlier failure", "Transient failure"):
            flow.data["stage"] = "GREEN_VERIFICATION"
            flow.correction(reason)
        flow.data["green_correction"] = {"candidate": flow.candidate_hash()}
        flow.recheck()
        self.assertEqual(flow.data["corrections"], 1)
        self.assertEqual([item["reason"] for item in flow.data["correction_history"]], ["Earlier failure"])

    def test_report_inert_markdown_and_old_state_compatibility(self):
        flow = self.make_flow()
        flow.data.pop("learning_candidates", None)
        flow.data.pop("correction_history", None)
        old_report = views.report_markdown(flow, views.status(flow))
        self.assertNotIn("Learning candidates", old_report,
                         "F005-learning: old state without keys must report cleanly")
        secret = synthetic_credentials()["api_key"]
        flow.data["learning_candidates"] = [{
            "task_id": "F900", "status": "pending",
            "title": "Avoid [link](https://example.com) *bold*",
            "rule": "Escape | pipe and _underscore_ in output. " + secret,
        }]
        report = views.report_markdown(flow, views.status(flow))
        self.assertIn("Learning candidates (pending)", report, "F005-learning: report must show section")
        self.assertNotIn(secret, report)
        self.assertIn(r"Escape \| pipe and \_underscore\_", report)
        self.assertNotIn("[link](https://example.com)", report,
                         "F005-learning: unescaped markdown link must be rendered inert")


class LearningReviewTest(unittest.TestCase):
    """Exercise the actual review stage and persisted state with fake providers and build checks."""

    def setUp(self):
        self.fixture = test_intake.PhaseThreeTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        with redirect_stdout(StringIO()):
            self.flow = self.fixture.approved_flow()
        provider = self.flow.providers
        original = provider.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "final-review":
                self.assertIn(self.flow.wording("final-review-learning"), prompt)
                result.data["learning_candidates"] = [{"title": "Fixture", "rule": "Fix the fixture."}]
            return result

        provider.invoke = invoke

    def test_inconclusive_reviews_cannot_fill_pending_slots(self):
        flow = self.flow
        for verdict in ("BLOCKED", "UNVERIFIED"):
            flow.providers.forced_verdicts["final-review"] = verdict
            with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "requires more evidence"):
                flow.advance()
            self.assertFalse(flow.data.get("learning_candidates"))
        with redirect_stdout(StringIO()):
            flow.advance()
        saved = json.loads(flow.state.file.read_text())
        self.assertEqual(saved["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual([c["title"] for c in saved["learning_candidates"]], ["Fixture"])

    def after_correction(self, approved):
        flow = self.flow
        flow.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        original = flow.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                path = flow.task["implementation_files"][0]
                result.data["changes"] = [{"path": path, "before": "implemented\n", "after": "corrected\n"}]
            elif result.data["stage"] == "final-review" and result.data["verdict"] == "APPROVED":
                result.data["learning_candidates"] = approved
            return result

        flow.providers.invoke = invoke
        with redirect_stdout(StringIO()):
            flow.advance()
        saved = json.loads(flow.state.file.read_text())
        self.assertEqual(saved["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(len(saved["correction_history"]), 1)
        return saved

    def test_approved_advice_replaces_same_title_from_rejected_candidate(self):
        advice = {"title": "Fixture", "rule": "Use a fresh fixture for each request."}
        saved = self.after_correction([advice])
        self.assertEqual(saved["learning_candidates"],
                         [{**advice, "task_id": self.flow.task["id"], "status": "pending"}])

    def test_approval_without_advice_clears_rejected_candidates(self):
        self.assertNotIn("learning_candidates", self.after_correction([]))

    def test_revised_scope_archives_learning_instead_of_reusing_it(self):
        flow = self.flow
        flow.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        with redirect_stdout(StringIO()):
            flow.advance(stop="FINAL_REVIEW")
            flow.implement("FINAL_REVIEW")
            self.assertTrue(flow.data["learning_candidates"])
            self.assertTrue(flow.data["correction_history"])
            flow.require_refinement()
        self.assertNotIn("learning_candidates", flow.data)
        self.assertNotIn("correction_history", flow.data)
        archives = (flow.state.directory / "history").glob("*.json")
        self.assertTrue(any(json.loads(path.read_text()).get("learning_candidates") for path in archives))

    def test_new_baseline_clears_the_previous_baselines_learning(self):
        flow = self.flow
        with redirect_stdout(StringIO()):
            flow.advance()
            flow.data["correction_history"] = [{"round": 1, "reason": "old", "source": "review"}]
            (flow.root / "README.md").write_text("Documentation changed.")
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            self.assertTrue(flow.approve("baseline", self.fixture.fixture.confirm))
        self.assertNotIn("learning_candidates", flow.data)
        self.assertNotIn("correction_history", flow.data)


if __name__ == "__main__":
    unittest.main()
