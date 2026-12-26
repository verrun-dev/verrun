"""Build recheck decision boundaries, pure rules, counterexamples, and end-to-end verification.

Covers:
1. Characterization of existing English messages, CLI/view callers, and test patch points.
2. Pure decision functions in `verrun.workflow_steps.build_recheck` with zero heavy imports and
   no candidate hashing when stage or marker already rules out a recheck.
3. Separation of explicit `--recheck` from the one-time automatic rebuild after an empty correction,
   including changed candidate, own-test failures, missing/legacy markers, interrupted stages,
   already-used auto_recheck across refinement/baseline resets, and strict candidate binding for notes.
4. Counterexamples and deterministic stop simulation:
   - Stale `verified_candidate` or missing `candidate` key never attributes a passed recheck note
     to a modified or unverified candidate.
   - A pending automatic rebuild that fails at the exact call-limit boundary completes its local
     stop cleanly without asking an unnecessary budget-extension question or granting unused extra calls.
"""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import main as app, views
from verrun.cli import cli
from verrun.core import Blocked, State, load_config
from verrun.intake import load_tasks
from verrun.provider_contract import AgentResult, ProcessResult
from verrun.workflow import Workflow


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "core.fsmonitor=false", *args], cwd=root, text=True
    ).strip()


def _make_python_repo(base: Path) -> tuple[Path, dict, dict]:
    root = (base / "repo").resolve()
    fixture = Path(__file__).resolve().parent / "fixtures/python-project"
    shutil.copytree(fixture, root)
    (root / ".gitignore").write_text("build/\n.verrun/local/\n__pycache__/\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Synthetic Tester")
    _git(root, "config", "user.email", "synthetic@example.invalid")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial baseline")
    (root / ".verrun/verrun.local.toml").write_text(
        "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n",
        encoding="utf-8",
    )
    cfg = load_config(root / ".verrun/verrun.toml")
    request = "Add subtract(a, b) to src/calc.py and test it in tests/test_calc.py."
    task = {
        "id": "F001",
        "directory": ".verrun/local/tasks/F001",
        "kind": "feature",
        "priority": "P1",
        "title": "Add subtract helper",
        "imported": False,
        "dependencies": [],
        "requires_source": [],
        "intake_hash": __import__("hashlib").sha256(request.encode()).hexdigest(),
    }
    tdir = root / task["directory"]
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "SPEC.md").write_text(f"# F001 · {task['title']}\n\n## Request\n\n{request}\n", encoding="utf-8")
    (tdir / "intake.json").write_text(json.dumps(task, indent=2) + "\n", encoding="utf-8")
    load_tasks(root, cfg)
    return root, cfg, cfg["tasks"]["F001"]


class _SyntheticProviders:
    """Deterministic offline provider stub with zero real CLI or network calls."""

    def __init__(self, root: Path, *, empty_corrections: set[int] | None = None,
                 final_verdicts: list[str] | None = None):
        self.root = root
        self.subscription = True
        self.claude = True
        self.retry_agent = False
        self.cancel = __import__("threading").Event()
        self.calls: list[tuple[str, str]] = []
        self.prompts: list[tuple[str, str]] = []
        self.empty_corrections = set(empty_corrections or ())
        self.final_verdicts = list(final_verdicts or [])
        self._correct_count = 0

    def ready(self, model, root):
        return None

    def invoke(self, role, model, prompt, cwd, schema):
        header = prompt.splitlines()[0]
        parts = [p.strip() for p in header.split("·")]
        stage = parts[1]
        self.calls.append((stage, role))
        self.prompts.append((stage, prompt))
        if stage == "refine":
            spec = (
                "# F001 · Add subtract helper\n\n"
                + "\n\n".join(
                    f"## {h}\n\nSynthetic {h.lower()} for subtract."
                    for h in (
                        "Problem", "User value", "Current behavior", "Desired behavior",
                        "Requirements", "Acceptance criteria", "Examples", "Scope",
                        "Security and compatibility", "Dependencies", "Out of scope", "Uncertainties",
                    )
                )
                + "\n"
            )
            data = {
                "verdict": "DELIVERED",
                "report": spec,
                "changes": [],
                "refinement": {
                    "outcome": "ready",
                    "title": "Add subtract helper",
                    "risk": "low",
                    "pipeline": "fast",
                    "verification": "green",
                    "paths": ["src/calc.py", "tests/test_calc.py"],
                    "findings": ["src/calc.py defines add only."],
                    "test_files": ["tests/test_calc.py"],
                    "implementation_files": ["src/calc.py"],
                    "red_suite": None,
                    "test_updates": [],
                },
            }
        elif stage == "tests":
            before = (cwd / "tests/test_calc.py").read_text(encoding="utf-8")
            addition = "\n    def test_subtract(self):\n        self.assertEqual(calc.subtract(5, 2), 3)\n"
            data = {
                "verdict": "DELIVERED",
                "report": "Added unit test for subtract.",
                "changes": [{"path": "tests/test_calc.py", "before": before, "after": before + addition}],
            }
        elif stage == "implement":
            before = (cwd / "src/calc.py").read_text(encoding="utf-8")
            addition = "\ndef subtract(a, b):\n    return a - b\n"
            data = {
                "verdict": "DELIVERED",
                "report": "Implemented subtract.",
                "changes": [{"path": "src/calc.py", "before": before, "after": before + addition}],
            }
        elif stage == "correct":
            self._correct_count += 1
            if self._correct_count in self.empty_corrections:
                changes = []
                report = "Build failure in unrelated check; candidate code needs no file changes."
            else:
                before = (cwd / "src/calc.py").read_text(encoding="utf-8")
                changes = [{"path": "src/calc.py", "before": before, "after": before + "\n# adjusted\n"}]
                report = "Adjusted src/calc.py."
            data = {"verdict": "DELIVERED", "report": report, "changes": changes}
        elif stage == "final-review":
            verdict = self.final_verdicts.pop(0) if self.final_verdicts else "APPROVED"
            findings = (
                [{"severity": "blocking", "origin": "introduced", "edits": ["src/calc.py"],
                  "text": "Add explicit comment in calc.py"}]
                if verdict == "CHANGES_REQUIRED" else []
            )
            data = {
                "verdict": verdict,
                "report": "Reviewed candidate.",
                "changes": [],
                "findings": findings,
                "test_changes_required": False,
                "learning_candidates": [],
            }
        else:
            raise AssertionError(f"Unexpected model stage: {stage}")
        return AgentResult(
            process=ProcessResult(["fake"], 0, 0.05, "", ""),
            data=data,
            model=model["model"],
            usage={"input_tokens": 10, "output_tokens": 10},
            session="fake-session",
        )


class _SyntheticQuality:
    """Offline quality runner returning queued GREEN build records without running external commands."""

    def __init__(self, outcomes: list):
        self.outcomes = list(outcomes)
        self.attended = True
        self.require_permit = False
        self.permit = None
        self.execution = SimpleNamespace(isolated=False, mode="local")
        self.cache = None
        self.inventories = {}
        self.cases = {}
        self.integration_patterns = None
        self.green_runs = 0

    def green(self, task, workspace, evidence, before, edited):
        self.green_runs += 1
        outcome = self.outcomes.pop(0) if self.outcomes else True
        if outcome is True:
            return [{
                "gate": "UNITTEST",
                "passed": True,
                "exit_code": 0,
                "tests": 2,
                "failures": 0,
                "errors": 0,
                "skipped": 0,
                "reports": {"tests": {"tests": 2, "failures": 0, "errors": 0, "skipped": 0}},
            }]
        return deepcopy(outcome)


def _unrelated_failed_build(*, gate: str = "UNITTEST", message: str = "transient socket bind error") -> list[dict]:
    return [{
        "gate": gate,
        "passed": False,
        "exit_code": 1,
        "tests": 2,
        "failures": 0,
        "errors": 1,
        "failure_details": [{
            "suite": "tests.test_other.OtherTest",
            "test": "test_unrelated_socket",
            "kind": "error",
            "type": "OSError",
            "message": message,
        }],
        "baseline": {"gate": f"{gate}-BASELINE", "passed": True, "tests": 1},
    }]


class RecheckCharacterizationTest(unittest.TestCase):
    """Existing English texts, CLI/view integration, and patch points that must remain intact."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.cfg, self.task = _make_python_repo(Path(self.tmp.name))

    def _flow(self) -> Workflow:
        state = State(self.root / ".verrun/local/F001", self.task)
        providers = _SyntheticProviders(self.root)
        quality = _SyntheticQuality([])
        return Workflow(self.root, self.cfg, self.task, state, providers, quality)

    def test_char_exact_english_refusal_and_stop_texts(self):
        flow = self._flow()
        flow.prepare()
        self.assertEqual(
            flow.recheck_refusal(),
            "--recheck only applies to a task that waits for a correction after failed build checks. "
            "F001 is not waiting for one.",
        )
        cand = flow.candidate_hash()
        flow.data.update(stage="IMPLEMENTATION", green_correction={"candidate": "0" * 64})
        self.assertEqual(
            flow.recheck_refusal(),
            "--recheck builds the candidate the failed checks saw, and the candidate has changed since.",
        )
        flow.data["green_correction"] = {"candidate": cand}
        self.assertIsNone(flow.recheck_refusal())

        self.assertEqual(
            flow.empty_correction_stop("correct-1/report.md", "correct"),
            "The writer proposed no file changes; its reasons are in correct-1/report.md. "
            "A resume replays this saved answer: add --retry-agent to ask again, "
            "or --recheck to build the same candidate again without a model call.",
        )
        self.assertEqual(
            flow.empty_correction_stop("implement-1/report.md", "implement"),
            "The writer proposed no file changes; its reasons are in implement-1/report.md. "
            "A resume replays this saved answer: add --retry-agent to ask again.",
        )
        flow.data.pop("green_correction")
        self.assertEqual(
            flow.empty_correction_stop("correct-1/report.md", "correct"),
            "The writer proposed no file changes; its reasons are in correct-1/report.md. "
            "A resume replays this saved answer: add --retry-agent to ask again.",
        )

    def test_rejected_candidate_does_not_consume_the_automatic_rebuild(self):
        flow = self._flow()
        flow.prepare()
        flow.auto = True
        flow.data.update(stage="IMPLEMENTATION", green_correction={"candidate": "changed"}, corrections=1)
        before = deepcopy(flow.data)
        with self.assertRaisesRegex(Blocked, "candidate has changed"):
            flow.auto_recheck("correct/report.md")
        self.assertEqual(flow.data, before)

    def test_char_patch_points_on_simple_namespace_and_views(self):
        stub = SimpleNamespace(
            auto=True,
            data={"green_correction": {"candidate": "c"}},
            recheck_refusal=lambda: None,
        )
        self.assertTrue(Workflow.auto_recheck_due(stub))
        stub.data["test_failures"] = [{"test": "test_calc.CalcTest.test_subtract"}]
        self.assertFalse(Workflow.auto_recheck_due(stub))

        note = (
            "The writer proposed no file changes; its reasons are in a.md. "
            "A resume replays this saved answer: add --retry-agent to ask again, "
            "or --recheck to build the same candidate again without a model call."
        )
        view_stub = SimpleNamespace(
            task={"id": "F001"},
            data={
                "stage": "BLOCKED",
                "resume_stage": "IMPLEMENTATION",
                "approvals": {},
                "events": [{"from": "IMPLEMENTATION", "to": "BLOCKED", "note": note}],
                "green_correction": {"candidate": "c"},
            },
            recheck_refusal=lambda: None,
        )
        step = views.writer_retry_step(view_stub)
        self.assertEqual(
            step["commands"],
            [f"{cli()} resume F001 --recheck", f"{cli()} resume F001 --retry-agent"],
        )
        view_stub.recheck_refusal = lambda: "changed"
        self.assertEqual(views.writer_retry_step(view_stub)["commands"], [f"{cli()} resume F001 --retry-agent"])

        def _raise_blocked():
            raise Blocked("no candidate")

        view_stub.recheck_refusal = _raise_blocked
        self.assertEqual(views.writer_retry_step(view_stub)["commands"], [f"{cli()} resume F001 --retry-agent"])

    def test_char_rebuild_passed_note_redacts_multiline_secrets_and_control_chars(self):
        flow = self._flow()
        flow.prepare()
        fake_secret = "sk-" + "A1b2C3d4E5f6" * 3
        records = _unrelated_failed_build(
            gate="UNITTEST",
            message=f"boom\x1b[2J {fake_secret[:14]}\n{fake_secret[14:]}\x07",
        )
        info = flow.first_build_failure(records)
        cand = flow.candidate_hash()
        flow.data["auto_recheck"] = {
            "candidate": cand,
            **info,
            "artifact": "correct-1/report.md",
            "outcome": "pending",
        }
        flow.data["verified_candidate"] = cand
        flow.rebuild_passed()
        note = flow.recheck_note()
        self.assertIsNotNone(note)
        self.assertTrue(note.isprintable())
        self.assertNotIn(fake_secret[:14], note)
        self.assertNotIn(fake_secret[14:], note)
        self.assertIn("First build failed: UNITTEST", note)
        self.assertIn("the unchanged candidate passed when built again.", note)


class PureBuildRecheckModuleTest(unittest.TestCase):
    """Tests for `verrun.workflow_steps.build_recheck` isolation, import footprint, and pre-hash gating."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.cfg, self.task = _make_python_repo(Path(self.tmp.name))

    def _flow(self) -> Workflow:
        state = State(self.root / ".verrun/local/F001", self.task)
        return Workflow(self.root, self.cfg, self.task, state, _SyntheticProviders(self.root), _SyntheticQuality([]))

    def test_fresh_process_import_loads_only_minimal_verrun_modules_without_cycles(self):
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(SRC)!r}); "
            "import verrun.workflow_steps.build_recheck as m; "
            "loaded = sorted(k for k in sys.modules if k == 'verrun' or k.startswith('verrun.')); "
            "forbidden = [k for k in ('os', 'pathlib', 'time', 'subprocess') if hasattr(m, k)]; "
            "print(json.dumps({'loaded': loaded, 'forbidden_attrs': forbidden}))"
        )
        raw = subprocess.check_output([sys.executable, "-B", "-c", code], text=True)
        info = json.loads(raw)
        self.assertEqual(
            info["loaded"],
            ["verrun", "verrun.workflow_steps", "verrun.workflow_steps.build_recheck"],
        )
        self.assertEqual(info["forbidden_attrs"], [])

    def test_no_candidate_hash_computed_when_stage_or_marker_excludes_recheck(self):
        flow = self._flow()
        flow.prepare()
        flow.candidate_hash = lambda: (_ for _ in ()).throw(
            AssertionError("candidate_hash() must not be called when stage or marker excludes recheck")
        )
        non_impl_stages = (
            "BACKLOG", "REFINED", "PLANNING", "PLAN_REVIEW", "TEST_IMPLEMENTATION",
            "RED_VERIFICATION", "GREEN_VERIFICATION", "FINAL_REVIEW",
            "FINAL_APPROVAL_REQUIRED", "COMPLETED", "CANCELLED",
        )
        for stage in non_impl_stages:
            flow.data.update(stage=stage, green_correction={"candidate": "abc"})
            self.assertIn("is not waiting for one", flow.recheck_refusal())
            flow.auto = True
            self.assertFalse(flow.auto_recheck_due())

        for interrupted in ("PAUSED", "BLOCKED", "FAILED"):
            flow.data.update(stage=interrupted, resume_stage="GREEN_VERIFICATION",
                             green_correction={"candidate": "abc"})
            self.assertIn("is not waiting for one", flow.recheck_refusal())
            self.assertFalse(flow.auto_recheck_due())

        for bad_marker in (None, {}, {"candidate": None}, {"candidate": ""}, {"candidate": 123}, True, "legacy"):
            flow.data.update(stage="IMPLEMENTATION", green_correction=bad_marker)
            self.assertIn("is not waiting for one", flow.recheck_refusal())
            self.assertFalse(flow.auto_recheck_due())

        flow.data.update(stage="IMPLEMENTATION", green_correction={"candidate": "abc"})
        flow.auto = False
        self.assertFalse(flow.auto_recheck_due())
        flow.auto = True
        flow.data["test_failures"] = [{"test": "t"}]
        self.assertFalse(flow.auto_recheck_due())
        flow.data.pop("test_failures")
        for prior in ({"outcome": "pending"}, {"outcome": "failed"}, {"outcome": "passed"}, True, None):
            flow.data["auto_recheck"] = prior
            self.assertFalse(flow.auto_recheck_due())

        for non_pending in (None, True, "legacy", {}, {"outcome": "passed", "candidate": "abc"},
                            {"outcome": "failed", "candidate": "abc"}, {"outcome": "pending"}):
            flow.data["auto_recheck"] = non_pending
            flow.rebuild_passed()

        for no_note in (None, True, "legacy", {}, {"outcome": "pending", "candidate": "abc", "note": "n"},
                        {"outcome": "failed", "candidate": "abc", "note": "n"},
                        {"outcome": "passed", "candidate": "abc", "note": ""},
                        {"outcome": "passed", "note": "missing candidate"}):
            flow.data["auto_recheck"] = no_note
            self.assertIsNone(flow.recheck_note())

    def test_pure_functions_cover_all_explicit_value_combinations(self):
        from verrun.workflow_steps import build_recheck as br

        self.assertEqual(br.effective_stage("PAUSED", "IMPLEMENTATION"), "IMPLEMENTATION")
        self.assertEqual(br.effective_stage("IMPLEMENTATION", "BACKLOG"), "IMPLEMENTATION")
        self.assertIsNone(br.refusal("F001", stage="BLOCKED", resume_stage="IMPLEMENTATION",
                                     marker={"candidate": "h1"}, candidate_hash="h1"))
        self.assertIn("changed since", br.refusal("F001", stage="IMPLEMENTATION",
                                                  marker={"candidate": "h1"}, candidate_hash="h2"))
        self.assertIn("is not waiting", br.refusal("F001", stage="GREEN_VERIFICATION",
                                                   marker={"candidate": "h1"}, candidate_hash="h1"))
        self.assertTrue(br.can_auto_recheck(auto=True, marker={"candidate": "h1"},
                                            has_test_failures=False, has_prior_auto_recheck=False))
        self.assertFalse(br.can_auto_recheck(auto=True, marker={"candidate": "h1"},
                                             has_test_failures=True, has_prior_auto_recheck=False))
        self.assertFalse(br.can_auto_recheck(auto=True, marker={"candidate": "h1"},
                                             has_test_failures=False, has_prior_auto_recheck=True))
        rb = br.plan_rollback(corrections=2, history_last_round=2, failures_seen_count=1)
        self.assertEqual((rb.new_corrections, rb.pop_history, rb.pop_failure_seen), (1, True, True))
        rb_zero = br.plan_rollback(corrections=0, history_last_round=None, failures_seen_count=0)
        self.assertEqual((rb_zero.new_corrections, rb_zero.pop_history, rb_zero.pop_failure_seen), (0, False, False))
        with self.assertRaises(ValueError):
            br.pending_record({}, "a.md")
        rec = br.pending_record({"candidate": "h1", "gate": "G", "first_failure": "F"}, "a.md")
        self.assertTrue(br.is_pending_for(rec, "h1"))
        self.assertFalse(br.is_pending_for(rec, "h2"))
        self.assertEqual(
            br.passed_note_text(gate=None, first_failure=None),
            "First build failed: a check, no failing test was reported; the unchanged candidate passed when built again.",
        )
        passed = {**rec, "outcome": "passed", "note": "First build failed: G, first failure F; the unchanged candidate passed when built again."}
        self.assertEqual(br.passed_note_for(passed, candidate_hash="h1", has_live_candidate=True, verified_candidate="h1"), passed["note"])
        self.assertIsNone(br.passed_note_for(passed, candidate_hash="h2", has_live_candidate=True, verified_candidate="h1"))
        self.assertEqual(br.passed_note_for(passed, candidate_hash=None, has_live_candidate=False, verified_candidate="h1"), passed["note"])


class WrongCandidateAndLegacyFormatTest(unittest.TestCase):
    """Counterexamples for wrong-candidate note attribution and legacy marker shapes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.cfg, self.task = _make_python_repo(Path(self.tmp.name))

    def _flow(self) -> Workflow:
        state = State(self.root / ".verrun/local/F001", self.task)
        return Workflow(self.root, self.cfg, self.task, state, _SyntheticProviders(self.root), _SyntheticQuality([]))

    def test_counterexample_stale_verified_candidate_never_attributes_passed_note_to_modified_candidate(self):
        flow = self._flow()
        flow.prepare()
        flow.data["edits"] = {"src/calc.py": "def add(a, b):\n    return a + b\n"}
        cand_v1 = flow.candidate_hash()
        flow.data["verified_candidate"] = cand_v1
        flow.data["auto_recheck"] = {
            "candidate": cand_v1,
            "gate": "UNITTEST",
            "first_failure": "OtherTest.test_socket",
            "outcome": "passed",
            "note": "First build failed: UNITTEST; the unchanged candidate passed when built again.",
        }
        self.assertIsNotNone(flow.recheck_note())

        # Candidate edits change in hand before verified_candidate is cleared (e.g. set-aside or in-flight edit).
        flow.data["edits"] = {"src/calc.py": "def add(a, b):\n    return a + b + 1\n"}
        cand_v2 = flow.candidate_hash()
        self.assertNotEqual(cand_v1, cand_v2)
        self.assertIsNone(
            flow.recheck_note(),
            "A passed recheck note for candidate C1 must never be attributed when current edits hash to C2",
        )

    def test_counterexample_legacy_note_without_candidate_key_never_matches_unverified_task(self):
        flow = self._flow()
        flow.prepare()
        flow.data.pop("verified_candidate", None)
        flow.data["auto_recheck"] = {
            "outcome": "passed",
            "note": "First build failed: legacy record without candidate hash.",
        }
        self.assertIsNone(flow.recheck_note())


class EndToEndAndSimulationStopMatrixTest(unittest.TestCase):
    """End-to-end fictional task, exact budget simulation, restart, competition, and baseline resets."""

    def _run_cli(self, root: Path, providers: _SyntheticProviders, quality: _SyntheticQuality,
                 *argv: str, answers: list[str] | None = None, at_tty: bool = True) -> tuple[int, str, str, list[str]]:
        asked: list[str] = []
        queue = list(answers or [])

        def fake_answer(prompt: str = "") -> str:
            asked.append(prompt)
            return queue.pop(0) if queue else ""

        out, err = StringIO(), StringIO()
        original_flow_for = app.flow_for

        def patched_flow_for(r, c, t, s, a=None):
            flow = original_flow_for(r, c, t, s, a)
            flow.providers = providers
            flow.quality = quality
            return flow

        with (
            patch.object(app, "flow_for", side_effect=patched_flow_for),
            patch.object(app, "at_terminal", return_value=at_tty),
            patch.object(app, "terminal_answer", side_effect=fake_answer),
            patch("builtins.input", side_effect=fake_answer),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = app.main(list(argv), root)
        return code, out.getvalue(), err.getvalue(), asked

    def test_e2e_fictional_task_auto_recheck_counts_call_restores_once_and_never_repeats_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _ = _make_python_repo(Path(tmp))
            providers = _SyntheticProviders(root, empty_corrections={1, 2})
            quality = _SyntheticQuality([_unrelated_failed_build(), True])

            code, out, err, asked = self._run_cli(root, providers, quality, "refine", "F001")
            self.assertEqual(code, 0, out + err)

            code, out, err, asked = self._run_cli(root, providers, quality, "run", "F001", "--auto")
            state = json.loads((root / ".verrun/local/F001/state.json").read_text(encoding="utf-8"))
            self.assertEqual((code, state["stage"]), (0, "COMPLETED"), out + err)
            self.assertEqual(asked, [], "fake quality needs no build permit prompt and no extra-call prompt")
            self.assertEqual(quality.green_runs, 2, "candidate built once, then rebuilt once without model call")
            self.assertEqual(
                [stage for stage, _ in providers.calls],
                ["refine", "tests", "implement", "correct", "final-review"],
            )
            self.assertEqual(state["model_calls"]["started"].get("correct"), 1, "used correction call stays counted")
            self.assertEqual(state["model_calls"]["extra"], 1)
            self.assertEqual(state["corrections"], 0, "correction count rolled back exactly once")
            self.assertEqual(state.get("correction_history") or [], [], "correction history rolled back once")
            self.assertEqual(state["auto_recheck"]["outcome"], "passed")

    def test_counterexample_failed_auto_recheck_at_exact_budget_asks_no_question_and_allows_later_owner_recheck(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _ = _make_python_repo(Path(tmp))
            providers = _SyntheticProviders(root, empty_corrections={1, 2})
            # Two consecutive transient failures during `--auto`, then passing when owner runs `--recheck`.
            quality = _SyntheticQuality([_unrelated_failed_build(), _unrelated_failed_build(), True])

            code, out, err, _ = self._run_cli(root, providers, quality, "refine", "F001")
            self.assertEqual(code, 0, out + err)

            # 1 refine + 3 planned (tests, implement, final-review) + 1 correction = 5 total calls!
            # Even if the terminal would answer "6" to a budget prompt, NO budget prompt may be asked when
            # the pending 0-call automatic rebuild fails, and no 2nd extra call may be granted!
            code, out, err, asked = self._run_cli(
                root, providers, quality, "run", "F001", "--auto", "--max-calls", "5", answers=["6"], at_tty=True
            )
            state = json.loads((root / ".verrun/local/F001/state.json").read_text(encoding="utf-8"))
            self.assertEqual(asked, [], f"Failed pending auto_recheck must ask 0 budget questions, got: {asked}")
            self.assertEqual(code, app.STOPPED, out + err)
            self.assertEqual((state["stage"], state.get("resume_stage")), ("BLOCKED", "IMPLEMENTATION"))
            self.assertEqual((state.get("auto_recheck") or {}).get("outcome"), "failed")
            self.assertIsNotNone(state.get("green_correction"), "green_correction must be saved for owner --recheck")
            self.assertEqual(state["model_calls"]["extra"], 1, "must never grant an unused 2nd extra call")
            self.assertEqual((state.get("autonomy") or {}).get("raised_call_limit", []), [])

            # Repeated `resume --auto --max-calls 5` never buys a second automatic rebuild.
            code2, out2, err2, asked2 = self._run_cli(
                root, providers, quality, "resume", "F001", "--auto", "--max-calls", "5", at_tty=True
            )
            self.assertEqual((code2, quality.green_runs, asked2), (app.STOPPED, 2, []), out2 + err2)

            # Once the local check environment is fixed, explicit `resume F001 --recheck --auto --max-calls 5`
            # completes within the original 5-call limit without raising `--max-calls` or calling `correct` again!
            code3, out3, err3, asked3 = self._run_cli(
                root, providers, quality, "resume", "F001", "--recheck", "--auto", "--max-calls", "5", at_tty=True
            )
            final_state = json.loads((root / ".verrun/local/F001/state.json").read_text(encoding="utf-8"))
            self.assertEqual((code3, final_state["stage"]), (0, "COMPLETED"), out3 + err3)
            self.assertEqual(asked3, [])
            self.assertEqual(quality.green_runs, 3)
            self.assertEqual(
                [stage for stage, _ in providers.calls],
                ["refine", "tests", "implement", "correct", "final-review"],
            )

        # Unattended (non-TTY) exact-budget run also finishes the local rebuild stop cleanly without LimitReached.
        with tempfile.TemporaryDirectory() as tmp_unattended:
            root_u, _, _ = _make_python_repo(Path(tmp_unattended))
            providers_u = _SyntheticProviders(root_u, empty_corrections={1})
            quality_u = _SyntheticQuality([_unrelated_failed_build(), _unrelated_failed_build(), True])
            self._run_cli(root_u, providers_u, quality_u, "refine", "F001", at_tty=False)
            code_u, out_u, err_u, asked_u = self._run_cli(
                root_u, providers_u, quality_u, "run", "F001", "--auto", "--max-calls", "5", at_tty=False
            )
            state_u = json.loads((root_u / ".verrun/local/F001/state.json").read_text(encoding="utf-8"))
            self.assertEqual((code_u, asked_u, state_u["stage"]), (app.STOPPED, [], "BLOCKED"), out_u + err_u)
            self.assertEqual(state_u["auto_recheck"]["outcome"], "failed")
            self.assertIsNotNone(state_u.get("green_correction"))

    def test_restart_competing_lock_and_new_baseline_never_double_spend_or_grant_new_permission(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, cfg, task = _make_python_repo(Path(tmp))
            providers = _SyntheticProviders(root, empty_corrections={1})
            quality = _SyntheticQuality([_unrelated_failed_build(), True])

            self._run_cli(root, providers, quality, "refine", "F001")
            state = State(root / ".verrun/local/F001", task)
            flow = Workflow(root, cfg, task, state, providers, quality)
            flow.auto = True
            flow.prepare()
            self.assertTrue(flow.approve("baseline", lambda *_: True))
            flow.advance()
            # Wait: above completed in one run; now simulate interruption mid-pending rebuild + competing lock.

        with tempfile.TemporaryDirectory() as tmp2:
            root, cfg, task = _make_python_repo(Path(tmp2))
            providers = _SyntheticProviders(root, empty_corrections={1})
            quality = _SyntheticQuality([])
            self._run_cli(root, providers, quality, "refine", "F001")
            state = State(root / ".verrun/local/F001", task)
            flow = Workflow(root, cfg, task, state, providers, quality)
            flow.auto = True
            flow.prepare()
            self.assertTrue(flow.approve("baseline", lambda *_: True))
            flow.data.update(
                stage="IMPLEMENTATION",
                corrections=1,
                correction_history=[{"round": 1, "source": "green", "reason": "UNITTEST failed"}],
                failures_seen=["sig-1"],
                edits={"src/calc.py": "def add(a, b):\n    return a + b\n"},
            )
            cand = flow.candidate_hash()
            flow.data["green_correction"] = {"candidate": cand, "gate": "UNITTEST", "first_failure": "f1"}
            self.assertTrue(flow.auto_recheck_due())
            flow.auto_recheck("correct-1/report.md")
            self.assertEqual((flow.data["stage"], flow.data["corrections"]), ("GREEN_VERIFICATION", 0))
            self.assertEqual(flow.data["auto_recheck"]["outcome"], "pending")

            # Competing second recheck() call immediately refuses and cannot decrement corrections again.
            self.assertIsNotNone(flow.recheck_refusal())
            with self.assertRaises(Blocked):
                flow.recheck()
            self.assertEqual(flow.data["corrections"], 0)

            # Competing OS lock on state refuses a concurrent writer cleanly.
            state.command = "resume"
            with state.lock():
                competing = State(root / ".verrun/local/F001", task)
                competing.command = "resume"
                with self.assertRaises(Blocked):
                    with competing.lock():
                        pass

            # Simulate restart after interruption (PAUSED during GREEN_VERIFICATION): pending rebuild finishes once,
            # and a subsequent new baseline never clears `auto_recheck` or buys a second automatic rebuild.
            flow.state.move("PAUSED", "Interrupted during GREEN")
            restarted = Workflow(root, cfg, task, State(root / ".verrun/local/F001", task), providers, _SyntheticQuality([True]))
            restarted.auto = True
            restarted.state.move(restarted.data["resume_stage"], "Explicit resume")
            restarted.rebuild_passed()
            self.assertEqual(restarted.data["auto_recheck"]["outcome"], "passed")

            base_test = (root / "tests/test_calc.py").read_text(encoding="utf-8")
            (root / "tests/test_calc.py").write_text("# baseline comment\n" + base_test, encoding="utf-8")
            _git(root, "add", "tests/test_calc.py")
            _git(root, "commit", "-qm", "drift baseline")
            drifted = Workflow(root, cfg, task, State(root / ".verrun/local/F001", task), providers, _SyntheticQuality([True]))
            drifted.auto = True
            with self.assertRaises(Blocked):
                drifted.prepare()
            drifted.require_refinement()
            self._run_cli(root, providers, _SyntheticQuality([True]), "refine", "F001")
            reloaded = Workflow(root, cfg, task, State(root / ".verrun/local/F001", task), providers, _SyntheticQuality([True]))
            reloaded.auto = True
            reloaded.prepare()
            self.assertTrue(reloaded.approve("baseline", lambda *_: True))
            reloaded.data.update(stage="IMPLEMENTATION", corrections=1, edits={"src/calc.py": "def add(a, b):\n    return a + b\n"})
            reloaded.data["green_correction"] = {"candidate": reloaded.candidate_hash()}
            self.assertFalse(reloaded.auto_recheck_due(), "new baseline/refinement must never buy a second auto_recheck")


class _SimulatedExit(BaseException):
    """The process ends right after a state write: nothing after it in the same command runs."""


class InterruptedRebuildTest(unittest.TestCase):
    """CARBON-FUNN 2: a process exit between the writes of a failed automatic rebuild never loses --recheck.

    Counterexample at 42afbbd: an exit right after the correction moved the task to IMPLEMENTATION left
    auto_recheck pending without green_correction, and `resume --recheck` was refused with two builds made.
    """

    run_cli = EndToEndAndSimulationStopMatrixTest._run_cli

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, _, _ = _make_python_repo(Path(tmp.name))
        self.providers = _SyntheticProviders(self.root, empty_corrections={1, 2})
        self.quality = _SyntheticQuality([_unrelated_failed_build(), _unrelated_failed_build(), True])
        self.assertEqual(self.run_cli(self.root, self.providers, self.quality, "refine", "F001")[0], 0)

    def state(self):
        return json.loads((self.root / ".verrun/local/F001/state.json").read_text(encoding="utf-8"))

    def write_state(self, data):
        (self.root / ".verrun/local/F001/state.json").write_text(json.dumps(data), encoding="utf-8")

    def cli(self, *argv):
        return self.run_cli(self.root, self.providers, self.quality, *argv)

    def run_with_exit(self, when):
        """`run --auto --max-calls 5`, ending the process right after the first state move that matches `when`."""
        original = State.move

        def move(state, stage, note):
            original(state, stage, note)
            if when(state, stage):
                raise _SimulatedExit()

        with patch.object(State, "move", move):
            with self.assertRaises(_SimulatedExit):
                self.cli("run", "F001", "--auto", "--max-calls", "5")

    def models(self):
        return [stage for stage, _ in self.providers.calls]

    def after_correction_of_failed_rebuild(self, state, stage):
        return stage == "IMPLEMENTATION" and self.quality.green_runs == 2

    def test_exit_after_the_correction_of_a_failed_rebuild_keeps_the_marker_and_the_explicit_recheck(self):
        self.run_with_exit(self.after_correction_of_failed_rebuild)
        saved = self.state()
        self.assertEqual((saved["stage"], saved["auto_recheck"]["outcome"]), ("IMPLEMENTATION", "failed"),
                         "the failed rebuild is saved in the same write as the correction")
        self.assertEqual(saved["green_correction"]["candidate"], saved["auto_recheck"]["candidate"])
        code, out, err, asked = self.cli("resume", "F001", "--recheck", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, final["stage"], asked), (0, "COMPLETED", []), out + err)
        self.assertEqual(self.quality.green_runs, 3, "exactly one more build, asked for by the owner")
        self.assertEqual(self.models(), ["refine", "tests", "implement", "correct", "final-review"])
        self.assertEqual(final["model_calls"]["extra"], 1, "no call was bought")

    def test_exit_after_the_correction_never_buys_a_second_automatic_rebuild(self):
        self.run_with_exit(self.after_correction_of_failed_rebuild)
        code, out, err, asked = self.cli("resume", "F001", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, asked, self.quality.green_runs), (app.STOPPED, [], 2), out + err)
        self.assertEqual((final["stage"], final["auto_recheck"]["outcome"]), ("BLOCKED", "failed"))
        self.assertTrue(final.get("green_correction"), "the owner can still ask for the build again")
        self.assertEqual(final["model_calls"]["extra"], 1, "no call was bought")

    def test_a_pending_rebuild_left_by_an_older_engine_is_settled_once_without_a_build_or_call(self):
        self.cli("run", "F001", "--auto", "--max-calls", "5")  # ends BLOCKED after the failed rebuild
        legacy = self.state()
        corrections_before = legacy["corrections"]
        legacy.update(stage="IMPLEMENTATION")
        legacy.pop("resume_stage", None)
        legacy.pop("green_correction")
        legacy["auto_recheck"]["outcome"] = "pending"
        self.write_state(legacy)
        code, out, err, asked = self.cli("resume", "F001", "--recheck", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, final["stage"], asked), (0, "COMPLETED", []), out + err)
        self.assertEqual(final["auto_recheck"]["outcome"], "failed")
        self.assertEqual(self.quality.green_runs, 3)
        self.assertEqual(self.models(), ["refine", "tests", "implement", "correct", "final-review"])
        self.assertEqual(final["corrections"], corrections_before - 1, "the recheck gives back one correction")

    def assert_rebuild_resumes_once(self):
        self.assertEqual(self.quality.green_runs, 1)
        self.assertEqual(self.models(), ["refine", "tests", "implement", "correct"])
        code, out, err, asked = self.cli("resume", "F001", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, final["stage"], asked), (0, "COMPLETED", []), out + err)
        self.assertEqual(final["auto_recheck"]["outcome"], "passed")
        self.assertEqual(self.quality.green_runs, 2)
        self.assertEqual(self.models(), ["refine", "tests", "implement", "correct", "final-review"])
        self.assertEqual((final["corrections"], final["model_calls"]["extra"]), (0, 1))

    def test_interrupt_during_rebuild_announcement_resumes_from_green(self):
        from verrun import progress
        from verrun.workflow_steps import build_recheck

        self.quality = _SyntheticQuality([_unrelated_failed_build(), True])
        say = progress.say

        def interrupt_announcement(message, *args, **kwargs):
            if message == build_recheck.AUTO_RECHECK_PROGRESS:
                raise KeyboardInterrupt
            return say(message, *args, **kwargs)

        with patch.object(progress, "say", interrupt_announcement):
            code, out, err, asked = self.cli("run", "F001", "--auto", "--max-calls", "5")
        self.assertEqual((code, asked), (130, []), out + err)
        saved = self.state()
        self.assertEqual((saved["stage"], saved["resume_stage"]), ("PAUSED", "GREEN_VERIFICATION"))
        self.assertEqual((saved["auto_recheck"]["outcome"], saved["corrections"]), ("pending", 0))
        self.assertNotIn("green_correction", saved)
        self.assert_rebuild_resumes_once()

    def test_interrupt_before_rebuild_transition_keeps_the_previous_correction_intact(self):
        self.quality = _SyntheticQuality([_unrelated_failed_build(), True])
        move = State.move

        def interrupt_transition(state, stage, note):
            if stage == "GREEN_VERIFICATION" and self.quality.green_runs == 1:
                raise KeyboardInterrupt
            return move(state, stage, note)

        with patch.object(State, "move", interrupt_transition):
            code, out, err, asked = self.cli("run", "F001", "--auto", "--max-calls", "5")
        self.assertEqual((code, asked), (130, []), out + err)
        saved = self.state()
        self.assertEqual((saved["stage"], saved["resume_stage"]), ("PAUSED", "IMPLEMENTATION"))
        self.assertNotIn("auto_recheck", saved)
        self.assertTrue(saved["green_correction"]["candidate"])
        self.assertEqual((saved["corrections"], saved["correction_history"][-1]["round"]), (1, 1))
        self.assertEqual(len(saved["failures_seen"]), 1)
        self.assert_rebuild_resumes_once()

    def test_exit_before_the_automatic_rebuild_ran_builds_it_once_on_resume(self):
        self.run_with_exit(lambda state, stage: stage == "GREEN_VERIFICATION" and self.quality.green_runs == 1
                           and (state.data.get("auto_recheck") or {}).get("outcome") == "pending")
        self.assertEqual(self.state()["auto_recheck"]["outcome"], "pending")
        code, out, err, asked = self.cli("resume", "F001", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, asked, self.quality.green_runs), (app.STOPPED, [], 2), out + err)
        self.assertEqual((final["stage"], final["auto_recheck"]["outcome"]), ("BLOCKED", "failed"))
        code, out, err, _ = self.cli("resume", "F001", "--auto", "--max-calls", "5")
        self.assertEqual((code, self.quality.green_runs), (app.STOPPED, 2), "never a second automatic rebuild")

    def test_a_pending_rebuild_with_a_changed_candidate_is_marked_failed_and_refuses_recheck(self):
        self.cli("run", "F001", "--auto", "--max-calls", "5")
        legacy = self.state()
        legacy.update(stage="IMPLEMENTATION")
        legacy.pop("resume_stage", None)
        legacy.pop("green_correction")
        legacy["auto_recheck"]["outcome"] = "pending"
        legacy["edits"]["src/calc.py"] += "# changed\n"
        self.write_state(legacy)
        code, out, err, asked = self.cli("resume", "F001", "--recheck", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, asked, self.quality.green_runs), (1, [], 2), out + err)
        self.assertEqual(final["auto_recheck"]["outcome"], "failed")
        self.assertNotIn("green_correction", final)

    def test_exit_after_a_passed_automatic_rebuild_keeps_the_passed_note_and_runs_no_third_build(self):
        self.quality = _SyntheticQuality([_unrelated_failed_build(), True])
        self.run_with_exit(lambda state, stage: stage == "FINAL_REVIEW")
        saved = self.state()
        self.assertEqual(saved["stage"], "FINAL_REVIEW")
        self.assertEqual(saved["auto_recheck"]["outcome"], "passed")
        self.assertTrue(saved["auto_recheck"].get("note"))
        code, out, err, asked = self.cli("resume", "F001", "--auto", "--max-calls", "5")
        final = self.state()
        self.assertEqual((code, final["stage"], asked, self.quality.green_runs), (0, "COMPLETED", [], 2), out + err)
        self.assertEqual(self.models(), ["refine", "tests", "implement", "correct", "final-review"])

    def test_settling_rule_keeps_the_marker_only_for_a_pending_rebuild_at_implementation(self):
        from verrun.workflow_steps import build_recheck as br
        pending = {"candidate": "h1", "gate": "G", "first_failure": "F", "outcome": "pending", "artifact": "a.md"}
        self.assertEqual(br.settle_interrupted(stage="IMPLEMENTATION", auto_recheck=pending),
                         {"candidate": "h1", "gate": "G", "first_failure": "F"})
        self.assertIsNotNone(br.settle_interrupted(stage="BLOCKED", resume_stage="IMPLEMENTATION",
                                                   auto_recheck=pending))
        for stage in ("GREEN_VERIFICATION", "FINAL_REVIEW", "COMPLETED"):
            self.assertIsNone(br.settle_interrupted(stage=stage, auto_recheck=pending), stage)
        self.assertIsNone(br.settle_interrupted(stage="IMPLEMENTATION", auto_recheck=pending,
                                                green_correction={"candidate": "h1"}))
        for done in ("failed", "passed"):
            self.assertIsNone(br.settle_interrupted(stage="IMPLEMENTATION",
                                                    auto_recheck={**pending, "outcome": done}))


if __name__ == "__main__":
    unittest.main()
