"""Negative and boundary tests for worst-case call ceiling (N, M) and per-provider token display."""
import json
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun import budget_hint, commands, live_status, status_views, views
from verrun.cli_commands import automatic_run as ar
from verrun.core import State, load_config
from verrun.task_views import approvals
from verrun.workflow import Workflow


class CallBoundsFormulaTest(unittest.TestCase):
    def cfg(self, k=2):
        return {"verrun": {"max_correction_iterations": k}}

    def test_exact_planned_and_worst_case_bounds(self):
        # k = 2, has_tests = True, verification = "red"
        self.assertEqual(
            budget_hint.call_bounds(self.cfg(2), planned=False, security_review=False,
                                    has_tests=True, verification="red"),
            (4, 34),
        )
        self.assertEqual(
            budget_hint.call_bounds(self.cfg(2), planned=True, security_review=False,
                                    has_tests=True, verification="red"),
            (7, 47),
        )
        self.assertEqual(
            budget_hint.call_bounds(self.cfg(2), planned=True, security_review=True,
                                    has_tests=True, verification="red"),
            (9, 55),
        )
        # Non-RED route adds 1 test-blame call per GREEN correction round (+k)
        self.assertEqual(
            budget_hint.call_bounds(self.cfg(2), planned=True, security_review=True,
                                    has_tests=True, verification="green"),
            (9, 57),
        )
        # k = 0 has no correction rounds, no auto_recheck, no progress extension
        # Fast k=0: refine(2) + tests(1) + implement(1) + final-review(1) + continuations(3) = 8
        self.assertEqual(
            budget_hint.call_bounds(self.cfg(0), planned=False, security_review=False,
                                    has_tests=True, verification="red"),
            (4, 8),
        )
        # No tests
        # Fast no tests k=2: refine(2) + tests(0) + impl(3+3+6) + final(1+2*(3+1)+0) + cont(3) = 26
        self.assertEqual(
            budget_hint.call_bounds(self.cfg(2), planned=False, security_review=False,
                                    has_tests=False, verification="green"),
            (3, 26),
        )

    def test_budget_for_uses_worst_case_and_respects_explicit_lower_limit(self):
        detail = {"test_files": ["tests/test_a.py"], "implementation_files": ["src/a.py"],
                  "verification": "red"}
        cfg = self.cfg(2)
        self.assertEqual(ar.budget_for(None, detail, planned=False, security_review=False, cfg=cfg), 34)
        self.assertEqual(ar.budget_for(None, detail, planned=True, security_review=False, cfg=cfg), 47)
        self.assertEqual(ar.budget_for(None, detail, planned=True, security_review=True, cfg=cfg), 55)
        # Unrefined conservative upper bound
        self.assertEqual(ar.budget_for(None, None, planned=False, security_review=False, cfg=cfg), 57)
        # Explicit lower --max-calls always wins
        self.assertEqual(ar.budget_for(5, detail, planned=True, security_review=True, cfg=cfg), 5)


class StartupDisplayTest(unittest.TestCase):
    def test_command_help_explains_dynamic_defaults(self):
        for command in ("new", "run", "resume"):
            with self.subTest(command=command):
                output = StringIO()
                with self.assertRaises(SystemExit) as result, redirect_stdout(output):
                    commands.build_parser().parse_args([command, "--help"])
                self.assertEqual(result.exception.code, 0)
                help_text = " ".join(output.getvalue().split())
                self.assertIn("route and correction limits", help_text)
                self.assertNotIn("Fast 8", help_text)


    def test_build_permit_question_shows_planned_and_worst_case_and_keeps_limit(self):
        flow = SimpleNamespace(
            task={"id": "F001", "kind": "feature", "test_files": ["tests/test_a.py"]},
            root=Path("/repo"),
            cfg={"verrun": {"max_correction_iterations": 2}, "quality": {"checks": [{"name": "UNITTEST"}]}},
            data={"refinement": {"test_files": ["tests/test_a.py"], "implementation_files": ["src/a.py"],
                                 "verification": "red"}},
            calls_made=lambda: 1,
            planned=lambda: True,
            security_review=lambda: True,
        )
        question = ar.build_permit_question(flow, 55, ".verrun/verrun.toml")
        self.assertIn("planned 9", question)
        self.assertIn("worst case 55", question)
        self.assertIn("within correction limits", question)
        self.assertIn("limit 55", question)

    def test_build_permit_question_handles_minimal_namespace_fallback(self):
        flow = SimpleNamespace(
            task={"id": "F001"},
            root=Path("/repo"),
            cfg={"quality": {"checks": [{"name": "UNITTEST"}]}},
            calls_made=lambda: 0,
        )
        question = ar.build_permit_question(flow, 8, "settings")
        self.assertIn("limit 8", question)

    def test_approvals_model_calls_preserves_opening_and_adds_task_frame(self):
        label, lines = approvals.model_calls([{"stage": "implement"}], ["implement by dev"],
                                             automatic=True, bounds=(7, 47))
        self.assertEqual(label, "Model calls")
        self.assertTrue(lines[0].startswith("Approving also says yes to these 1 model call"))
        joined = "\n".join(lines)
        self.assertIn("planned 7", joined)
        self.assertIn("worst case 47", joined)
        self.assertIn("within correction limits", joined)


class PerProviderTokenDisplayTest(unittest.TestCase):
    def test_provider_usage_can_be_null_when_a_call_was_interrupted(self):
        summary = live_status.provider_token_summary([{"provider": "codex", "usage": None}])
        self.assertEqual(summary["codex"]["calls_without_usage"], 1)
        self.assertEqual(summary["codex"]["cache_accounting"], "included_in_input")


    def test_summarizes_claude_and_codex_cache_accounting_and_marks_missing_usage(self):
        runs = [
            {"provider": "claude", "stage": "plan", "usage": {
                "input_tokens": 1000, "output_tokens": 200,
                "cache_read_input_tokens": 500, "cache_creation_input_tokens": 100,
            }},
            {"provider": "claude", "stage": "review", "usage": {}},
            {"provider": "codex", "stage": "implement", "usage": {
                "input_tokens": 3000, "output_tokens": 400, "cached_input_tokens": 1200,
            }},
            {"provider": "gemini", "stage": "final-review", "usage": {}},
        ]
        summary = live_status.provider_token_summary(runs)
        self.assertEqual(summary["claude"]["cache_accounting"], "separate_from_input")
        self.assertEqual(summary["claude"]["input"], 1000)
        self.assertEqual(summary["claude"]["output"], 200)
        self.assertEqual(summary["claude"]["cache_read"], 500)
        self.assertEqual(summary["claude"]["cache_write"], 100)
        self.assertEqual(summary["claude"]["calls_without_usage"], 1)

        self.assertEqual(summary["codex"]["cache_accounting"], "included_in_input")
        self.assertEqual(summary["codex"]["input"], 3000)
        self.assertEqual(summary["codex"]["cache_read"], 1200)
        self.assertEqual(summary["codex"]["calls_without_usage"], 0)

        self.assertEqual(summary["gemini"]["calls_with_usage"], 0)
        self.assertEqual(summary["gemini"]["calls_without_usage"], 1)

        lines = "\n".join(status_views.token_usage_lines(summary))
        self.assertIn("claude", lines)
        self.assertIn("separate from input", lines)
        self.assertIn("1/2", lines)
        self.assertIn("without token data", lines)
        self.assertIn("codex", lines)
        self.assertIn("included in input", lines)
        self.assertIn("gemini", lines)
        self.assertIn("unreported", lines)

    def test_status_exposes_token_usage_in_json_and_text_without_touching_state(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
        (root / ".verrun/verrun.local.toml").write_text(
            "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
        )
        cfg = load_config(root / ".verrun/verrun.toml")
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                "priority": "P2", "title": "Calc", "imported": False, "dependencies": []}
        tdir = root / task["directory"]
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "SPEC.md").write_text("# F001 · Calc\n")
        (tdir / "intake.json").write_text(json.dumps(task))
        state = State(root / ".verrun/local/F001", task)
        state.data["runs"] = [
            {"provider": "claude", "stage": "plan", "usage": {"input_tokens": 1200, "output_tokens": 300,
                                                              "cache_read_input_tokens": 400}},
            {"provider": "codex", "stage": "implement", "usage": {}},
        ]
        state.data["model_calls"] = {"planned": {"plan": 1, "implement": 1}, "started": {"plan": 1, "implement": 1},
                                     "extra": 0}
        state.save()
        flow = Workflow(root, cfg, task, state, None, None)
        info = views.status(flow, settled=True)
        self.assertIn("token_usage", info)
        self.assertEqual(info["token_usage"]["claude"]["cache_accounting"], "separate_from_input")
        self.assertEqual(info["token_usage"]["codex"]["calls_without_usage"], 1)
        # state.json model_calls keys stay untouched (test_controller invariant)
        self.assertEqual(set(state.data["model_calls"].keys()), {"planned", "started", "extra"})
        rendered = status_views.status_text(info)
        self.assertIn("Tokens", rendered)
        self.assertIn("separate from input", rendered)
        self.assertIn("unreported", rendered)


class ExactCeilingBoundaryTest(unittest.TestCase):
    def test_auto_run_completes_at_exact_ceiling_and_stops_one_short(self):
        import test_auto_run as autorun

        def run_with_limit(limit):
            case = autorun.AutoRun("run")
            case.setUp()
            try:
                case.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
                code, output = case.auto(*autorun.NEW, "--max-calls", str(limit))
                return code, output, case.stages(), case.state()
            finally:
                case.tearDown()

        # Fast with 1 final-review correction needs exactly 6 calls:
        # refine, tests, implement, final-review, correct, final-review.
        code_ok, out_ok, stages_ok, state_ok = run_with_limit(6)
        self.assertEqual((code_ok, state_ok["stage"]), (0, "COMPLETED"), out_ok)
        self.assertEqual(stages_ok, ["refine", "tests", "implement", "final-review", "correct", "final-review"])

        # One call short (5): stops BEFORE starting `correct` so the review is reserved.
        code_short, out_short, stages_short, state_short = run_with_limit(5)
        self.assertEqual(code_short, autorun.app.STOPPED, out_short)
        self.assertEqual(stages_short, ["refine", "tests", "implement", "final-review"])
        self.assertIn("Model call limit reached", out_short)
        self.assertEqual(state_short["events"][-1].get("code"), "model_call_limit")


if __name__ == "__main__":
    unittest.main()
