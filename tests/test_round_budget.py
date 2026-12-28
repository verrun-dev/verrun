"""Round-budget calculation, atomic reviewer groups, clear prompts, and mid-prompt re-verification.

Characterization tests lock existing behavior on the 0.4.0 baseline; defect-detecting tests exercise
the new RoundBudget summary, atomic sequential/final review grouping, prompt wording, and binding
re-checks across engine, CLI, views.status JSON, and ReadOnlyController.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mixed_findings import MixedFixture
from verrun import budget_hint, call_budget, main, views
from verrun.build_execution import BuildPermit
from verrun.call_budget import LimitReached, REFUSED_BATCH, Unauthorized
from verrun.cli_commands import automatic_run as ar
from verrun.controller import Controller, ReadOnlyController
from verrun.core import Blocked, State, load_config
from verrun.workflow import Workflow


def _snapshot_dir(folder: Path) -> dict[str, tuple[int, int, bytes]]:
    return {
        p.relative_to(folder).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size, p.read_bytes())
        for p in sorted(folder.rglob("*")) if p.is_file()
    }


class ConsentWordingTest(unittest.TestCase):
    def test_pausing_and_authorizing_are_distinct(self):
        flow = SimpleNamespace(cfg={"quality": {"checks": []}}, task={"id": "F123"}, root="/local",
                               calls_made=lambda: 3)
        permit = ar.build_permit_question(flow, 8, "settings")
        self.assertIn("No merge or push", permit)
        self.assertIn("limit 8", permit)
        interruption = ar.crash_question([{}])
        self.assertIn("count as used", interruption)
        for prompt in (permit, interruption, ar.correction_question("review")):
            self.assertIn("No or Enter", prompt)
            self.assertTrue(prompt.endswith("[y/N] "))
        self.assertFalse(ar.affirmative(""))
        self.assertFalse(ar.affirmative("n"))


class CharacterizationTest(unittest.TestCase):
    """Existing contracts that must pass both before and after Task 1."""

    def test_char_budget_stop_explanation_and_status_version(self):
        stop = budget_hint.BudgetStop(used=8, needed=2, cap=9, reserved=0)
        text = stop.explanation()
        self.assertIn("It has used 8.", text)
        self.assertIn("It needs 2 more.", text)
        self.assertIn("Current limit: 9.", text)
        self.assertIn("at least 10 calls", text)
        self.assertIn("Raising the limit is your decision.", text)

    def test_char_readonly_controller_fixed_keys_when_not_budget_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
            (root / ".verrun/verrun.local.toml").write_text(
                "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
            )
            task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                    "priority": "P2", "title": "Calc", "imported": False, "dependencies": []}
            tdir = root / task["directory"]
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "SPEC.md").write_text("# F001\n")
            (tdir / "intake.json").write_text(json.dumps(task))
            state = State(root / ".verrun/local/F001", task)
            state.data["stage"] = "REFINED"
            state.data["refinement"] = {"outcome": "ready", "risk": "low", "verification": "green",
                                        "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]}
            state.save()
            ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
            result = ro.call("status", {"task": "F001"})
            self.assertEqual(set(result), {"schema_version", "id", "stage", "stop_code", "needs_approval", "model_calls"})
            self.assertEqual(result["schema_version"], 1)

    def test_char_m6_unknown_outcome_blocks_auto_and_non_tty(self):
        self.assertFalse(ar.can_confirm_interruption(at_terminal=False, auto_person=True, interactive=True))
        self.assertFalse(ar.can_confirm_interruption(at_terminal=True, auto_person=False, interactive=True))
        self.assertFalse(ar.can_confirm_interruption(at_terminal=True, auto_person=None, interactive=False))
        self.assertTrue(ar.can_confirm_interruption(at_terminal=True, auto_person=None, interactive=True))

    def test_char_status_reads_never_write_or_grant_permits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
            (root / ".verrun/verrun.local.toml").write_text(
                "[verrun]\nsubscription_confirmed = false\nclaude_authorized = false\n"
            )
            cfg = load_config(root / ".verrun/verrun.toml")
            task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                    "priority": "P2", "title": "Calc", "imported": False, "dependencies": []}
            tdir = root / task["directory"]
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "SPEC.md").write_text("# F001\n")
            (tdir / "intake.json").write_text(json.dumps(task))
            state = State(root / ".verrun/local/F001", task)
            state.data.update(
                stage="PAUSED", resume_stage="IMPLEMENTATION", pipeline="standard",
                events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "2026-12-26T10:00:00+00:00",
                         "note": "Model call limit reached: 8 of 9 used"}],
                runs=[{"stage": "implement"} for _ in range(8)],
                autonomy={"limit": 9},
            )
            state.save()
            local = root / ".verrun/local"
            before = _snapshot_dir(local)
            flow = Workflow(root, cfg, task, state, None, None)
            info = views.status(flow, settled=True)
            self.assertEqual(info["status_version"], 1)
            ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
            ro.call("status", {"task": "F001"})
            self.assertEqual(_snapshot_dir(local), before)

    def test_char_build_permit_never_grants_model_or_subscription_consent(self):
        cfg = {"verrun": {"subscription_confirmed": False, "claude_authorized": False}}
        args = SimpleNamespace(subscription_only=False, authorize_claude=False)
        permit = BuildPermit(Path("/tmp/r"), "F001", "setup", "run-1", execution_mode="local")
        self.assertIsNotNone(permit)
        self.assertEqual(ar.permissions(cfg, args), (False, False))


class RoundBudgetCalculationTest(unittest.TestCase):
    """Pure typed RoundBudget calculation and client consistency."""

    def test_estimates_and_stale_stops_do_not_request_permission(self):
        for code in (None, "baseline_changed", "scope_extension", "approval", "attention", "cancelled"):
            with self.subTest(code=code):
                info = budget_hint.compute_round_budget(
                    stage="IMPLEMENTATION", used=3, allowance={"planned": {}, "started": {}},
                    needed=1, stop_code=code,
                    stopped="Waiting for your yes to 1 model call" if code else None,
                )
                self.assertEqual(info.extra, 1)
                self.assertIsNone(info.recommended_action)

    def test_manual_refusal_is_not_covered_by_reservations_for_other_stages(self):
        flow = SimpleNamespace(data={"stage": "CHANGES_REQUIRED", "model_calls": {
            "planned": {"tests": 1, "implement": 1, "final-review": 1}, "started": {}, "extra": 0,
        }})
        info = views.next_round_budget(flow, used=5, stopped="Waiting for your yes to 3 model calls beyond the 8 approved")
        self.assertEqual((info.reason, info.extra), ("extra_calls", 3))
        self.assertIsNone(info.minimum_total)

    def test_refused_extras_and_whole_round_have_different_meanings(self):
        started = {"plan": 1, "review": 3, "tests": 1, "implement": 1, "final-review": 1}
        grant = {"planned": {**started, "final-review": 2}, "started": started, "extra": 0}
        data = {"stage": "IMPLEMENTATION", "corrections": 1, "model_calls": grant}
        group = [{"stage": stage, "role": role, "provider": "fake", "model": "fake"} for stage, role in
                 (("correct", "developer"), ("final-review", "security_reviewer"), ("final-review", "code_reviewer"))]
        flow = SimpleNamespace(data=data, call_limit=9, auto=True, more_calls=None, calls_made=lambda: 7,
                               state=SimpleNamespace(save=lambda: None, directory=SimpleNamespace(glob=lambda _: [])),
                               timer=SimpleNamespace(confirm_extra_calls=lambda callback: callback()),
                               candidate_hash=lambda: "same", planned_calls=lambda: group[1:],
                               security_review=lambda: True)
        with self.assertRaises(Unauthorized) as refusal:
            call_budget.spend(flow, group[:1], because="correction", defer_start=True)
        note = str(refusal.exception)
        batch = data[REFUSED_BATCH]
        self.assertEqual((batch["calls"], batch["reserved"]), (2, 1))
        terminal = views.budget_stop(flow, note, 7)

        def summary():
            return views.next_round_budget(flow, used=7, stop_code="call_limit", stopped=note)

        result = summary()
        self.assertEqual((result.needed, result.extra, result.minimum_total), (3, 2, 10))
        self.assertEqual(terminal.used + terminal.needed, result.minimum_total)
        for key, value in (("used", 6), ("reserved", 0), ("candidate", "changed"), ("stage", "FINAL_REVIEW")):
            with self.subTest(key=key), patch.dict(batch, {key: value}):
                self.assertIsNone(summary().minimum_total)
        with patch.dict(grant["started"], {"final-review": 2}):
            self.assertIsNone(summary().minimum_total)
        with self.assertRaises(LimitReached) as limit:
            call_budget.keep_limit(flow, 3)
        whole = views.next_round_budget(flow, used=7, stop_code="call_limit", stopped=str(limit.exception))
        self.assertEqual((whole.needed, whole.extra, whole.minimum_total), (3, 2, 10))

    def test_partial_reservation_spend_refusal_matches_across_terminal_json_and_readonly_controller(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
            (root / ".verrun/verrun.local.toml").write_text(
                "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
            )
            cfg = load_config(root / ".verrun/verrun.toml")
            task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                    "priority": "P2", "title": "Calc", "imported": False, "dependencies": []}
            tdir = root / task["directory"]
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "SPEC.md").write_text("# F001\n")
            (tdir / "intake.json").write_text(json.dumps(task))
            state = State(root / ".verrun/local/F001", task)
            started = {"plan": 1, "review": 3, "tests": 1, "implement": 1, "final-review": 1}
            grant = {"planned": {**started, "final-review": 2}, "started": dict(started), "extra": 0}
            state.data.update(
                stage="IMPLEMENTATION", pipeline="standard", corrections=1,
                refinement={"outcome": "ready", "risk": "security", "verification": "green",
                            "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]},
                model_calls=grant,
                autonomy={"limit": 9},
                runs=[{"stage": "plan"}, {"stage": "review"}, {"stage": "review"}, {"stage": "review"},
                      {"stage": "tests"}, {"stage": "implement"}, {"stage": "final-review"}],
                edits={"src/calc.py": "x = 1\n"},
            )
            state.save()
            for stage, count in started.items():
                for idx in range(count):
                    run_dir = state.directory / f"{stage}-role-{idx}"
                    run_dir.mkdir(parents=True, exist_ok=True)
                    (run_dir / "result.json").write_text(json.dumps({
                        "stage": stage, "verdict": "DELIVERED", "finished_at": "2026-12-26T09:00:00+00:00",
                    }))
            flow = Workflow(root, cfg, task, state, None, None)
            flow.auto = True
            flow.call_limit = 9
            flow.more_calls = None
            group = [
                flow.call("correct", "developer"),
                flow.call("final-review", "security_reviewer"),
                flow.call("final-review", "code_reviewer"),
            ]
            with patch.object(Workflow, "candidate_hash", return_value="cand-1"):
                with patch.object(flow, "planned_calls", return_value=group[1:]):
                    with self.assertRaises(Unauthorized) as refusal:
                        call_budget.spend(flow, group[:1], because="correction", defer_start=True)
                note = str(refusal.exception)
                state.data.update(
                    stage="PAUSED", resume_stage="IMPLEMENTATION",
                    events=[{"from": "IMPLEMENTATION", "to": "PAUSED", "at": "2026-12-26T10:00:00+00:00",
                             "note": note}],
                )
                state.save()
                approvals_before = dict(state.data["approvals"])
                extra_before = state.data["model_calls"]["extra"]

                info = views.status(flow, settled=True)
                ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
                ro_info = ro.call("status", {"task": "F001"})
                terminal = views.budget_stop(flow, note, 7)

                self.assertEqual(terminal.used + terminal.needed, 10)
                self.assertIn("at least 10 calls", terminal.explanation())
                self.assertIn("at least 10 calls", info["next"]["text"])
                self.assertNotIn("at least 9", info["next"]["text"])
                cmds = " ".join(info["next"]["commands"])
                self.assertIn("--max-calls N", cmds)
                self.assertNotIn("--max-calls 9", cmds)
                expected = {
                    "stage": "IMPLEMENTATION",
                    "reason": "call_limit",
                    "used": 7,
                    "reserved": 1,
                    "needed": 3,
                    "extra": 2,
                    "limit": 9,
                    "minimum_total": 10,
                    "recommended_action": "resume_with_limit",
                }
                for key, val in expected.items():
                    self.assertEqual(info["next_round"][key], val, f"views.status {key}")
                    self.assertEqual(ro_info["next_round"][key], val, f"ReadOnlyController {key}")
                self.assertEqual(state.data["approvals"], approvals_before)
                self.assertEqual(state.data["model_calls"]["extra"], extra_before)

    def test_round_budget_distinguishes_zero_from_unknown_and_avoids_double_counting(self):
        # 1. Exact case from task order: 8 used or reserved, 2 new needed, current limit 9 -> minimum total 10.
        rb = budget_hint.compute_round_budget(
            stage="FINAL_REVIEW",
            used=6,
            allowance={"planned": {"final-review": 2}, "started": {}, "extra": 0},
            needed=2,
            limit=9,
            stop_code="call_limit",
            stopped="Model call limit reached: 6 of 9 used",
            purpose="final review",
        )
        self.assertIsInstance(rb, budget_hint.RoundBudget)
        self.assertEqual((rb.used, rb.reserved, rb.needed, rb.extra), (6, 2, 2, 0))
        self.assertEqual(rb.minimum_total, 8)
        self.assertEqual(rb.limit, 9)
        self.assertEqual(rb.reason, "call_limit")
        self.assertEqual(rb.recommended_action, "resume_with_limit")

        # 2. Extra round with reserved tail: 6 used + 2 reserved, 2 extra needed, current limit 9 -> min total 10 (NOT 12).
        rb_extra = budget_hint.compute_round_budget(
            stage="CHANGES_REQUIRED",
            used=6,
            allowance={"planned": {"plan": 1, "review": 2, "implement": 1, "final-review": 1},
                       "started": {"plan": 1, "review": 2}, "extra": 0},
            needed=2,
            limit=9,
            stop_code="call_limit",
            stopped="Waiting for your yes to 2 model calls beyond the 5 approved",
            purpose="final review",
        )
        self.assertEqual((rb_extra.used, rb_extra.reserved, rb_extra.needed, rb_extra.extra), (6, 2, 2, 0))
        self.assertEqual(rb_extra.minimum_total, 8)

        rb_uncovered = budget_hint.compute_round_budget(
            stage="FINAL_REVIEW",
            used=8,
            allowance={"planned": {"final-review": 2}, "started": {"final-review": 2}, "extra": 0},
            needed=2,
            limit=9,
            stop_code="call_limit",
            stopped="Model call limit reached: 8 of 9 used",
            purpose="final review",
        )
        self.assertEqual((rb_uncovered.used, rb_uncovered.reserved, rb_uncovered.needed, rb_uncovered.extra),
                         (8, 0, 2, 2))
        self.assertEqual(rb_uncovered.minimum_total, 10)

        # 3. Non-model stage: needed is explicitly 0 (NOT None).
        rb_zero = budget_hint.compute_round_budget(
            stage="RED_VERIFICATION", used=2, allowance=None, needed=0, limit=8,
        )
        self.assertEqual(rb_zero.needed, 0)
        self.assertIsNone(rb_zero.reserved)
        self.assertIsNone(rb_zero.extra)
        self.assertIsNone(rb_zero.minimum_total)

        # 4. Unknown needed (e.g., stale refused_batch): needed is None (NOT 0).
        rb_unknown = budget_hint.compute_round_budget(
            stage="FINAL_REVIEW", used=8, allowance={"planned": {"final-review": 2}, "started": {"final-review": 2}, "extra": 0},
            needed=None, limit=9, stop_code="call_limit",
        )
        self.assertIsNone(rb_unknown.needed)
        self.assertIsNone(rb_unknown.extra)
        self.assertIsNone(rb_unknown.minimum_total)

        # 5. Active working task: never recommends resume or new calls.
        rb_active = budget_hint.compute_round_budget(
            stage="IMPLEMENTATION", used=3, allowance={"planned": {"implement": 1}, "started": {"implement": 1}, "extra": 0},
            needed=1, limit=8, active=True,
        )
        self.assertEqual(rb_active.recommended_action, "wait_for_active_run")

        # 6. Unknown outcome (M6): always requires interactive owner confirmation.
        rb_m6 = budget_hint.compute_round_budget(
            stage="PAUSED", used=3, allowance={"planned": {"implement": 1}, "started": {"implement": 1}, "extra": 0},
            needed=1, limit=8, unknown_outcome=True,
        )
        self.assertEqual(rb_m6.recommended_action, "confirm_interruption_at_terminal")

    def test_views_status_and_readonly_controller_expose_matching_next_round_for_budget_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
            (root / ".verrun/verrun.local.toml").write_text(
                "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
            )
            cfg = load_config(root / ".verrun/verrun.toml")
            task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                    "priority": "P2", "title": "Calc", "imported": False, "dependencies": []}
            tdir = root / task["directory"]
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "SPEC.md").write_text("# F001\n")
            (tdir / "intake.json").write_text(json.dumps(task))
            state = State(root / ".verrun/local/F001", task)
            state.data.update(
                stage="PAUSED", resume_stage="FINAL_REVIEW", pipeline="standard",
                refinement={"outcome": "ready", "risk": "security", "verification": "green",
                            "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]},
                model_calls={"planned": {"final-review": 2}, "started": {"final-review": 2}, "extra": 0},
                autonomy={"limit": 9},
                events=[{"from": "FINAL_REVIEW", "to": "PAUSED", "at": "2026-12-26T10:00:00+00:00",
                         "note": "Model call limit reached: 8 of 9 used"}],
                runs=[{"stage": "implement"} for _ in range(8)],
                edits={"src/calc.py": "x = 1\n"},
            )
            state.save()
            for index in range(8):
                run_dir = state.directory / f"implement-developer-{index}"
                run_dir.mkdir(parents=True, exist_ok=True)
                (run_dir / "result.json").write_text(json.dumps({
                    "stage": "implement", "verdict": "DELIVERED", "finished_at": "2026-12-26T09:00:00+00:00"
                }))
            flow = Workflow(root, cfg, task, state, None, None)
            info = views.status(flow, settled=True)
            ctrl = Controller(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
            ro = ReadOnlyController(root, lambda r, c, t, s: Workflow(r, c, t, s, None, None), lambda f: None)
            ctrl_info = ctrl.call("status", {"task": "F001"})
            ro_info = ro.call("status", {"task": "F001"})
            self.assertEqual(info["status_version"], 1)
            self.assertEqual(ro_info["schema_version"], 1)
            self.assertIn("next_round", info)
            self.assertEqual(info["next_round"], ctrl_info["next_round"])
            self.assertEqual(info["next_round"], ro_info["next_round"])
            nr = info["next_round"]
            self.assertEqual(nr["used"], 8)
            self.assertEqual(nr["reserved"], 0)
            self.assertEqual(nr["needed"], 2)
            self.assertEqual(nr["extra"], 2)
            self.assertEqual(nr["limit"], 9)
            self.assertEqual(nr["minimum_total"], 10)
            self.assertEqual(nr["reason"], "call_limit")
            self.assertEqual(nr["purpose"], "final review")
            self.assertEqual(nr["recommended_action"], "resume_with_limit")


class PromptWordingAndReverificationTest(unittest.TestCase):
    """Clear singular/dual/plural prompts, Enter consequence, invalid input, and mid-prompt drift checks."""

    def test_extra_call_prompt_shows_task_purpose_group_and_enter_consequence(self):
        one = ar.model_question("extra", 1, task_id="F001", purpose="correction")
        self.assertIn("F001 needs 1 extra call for correction. Allow it now? [y/N] ", one)
        self.assertIn("Enter pauses here. No new calls will start.", one)

        two = ar.model_question("extra", 2, task_id="F001", purpose="final review")
        self.assertIn("F001 needs 2 extra calls for final review. Allow both now? [y/N] ", two)
        self.assertIn("Enter pauses here. No new calls will start.", two)

        three = ar.model_question("extra", 3, task_id="F001", purpose="plan revision and review")
        self.assertIn("F001 needs 3 extra calls for plan revision and review. Allow all 3 now? [y/N] ", three)
        self.assertIn("Enter pauses here. No new calls will start.", three)

        self.assertEqual(ar.model_question("authorize"), "Use this Claude account for this command? [y/N] ")
        self.assertEqual(ar.model_question("start", 1), "Run this model? [y/N] ")
        self.assertEqual(ar.model_question("start", 2), "Run these models? [y/N] ")

    def test_budget_prompt_shows_used_or_reserved_new_needed_current_and_min_total(self):
        prompt = ar.budget_prompt("F001", current=9, required=10, used_or_reserved=8, extra=2, reason="final review")
        self.assertIn("8 used or reserved.", prompt)
        self.assertIn("2 new needed for final review.", prompt)
        self.assertIn("Current limit 9.", prompt)
        self.assertIn("Minimum new total 10.", prompt)
        self.assertIn("Enter a new total call limit of at least 10", prompt)
        self.assertIn("press Enter to pause", prompt)

        retry = ar.budget_prompt("F001", current=9, required=10, used_or_reserved=8, extra=2,
                                 reason="final review", too_low=9)
        self.assertIn("9 is too low", retry)
        self.assertIn("Minimum new total 10.", retry)

    def test_budget_prompt_rejects_yes_invalid_eof_ctrl_c_and_leaves_counters_unchanged(self):
        class TrackedFlow:
            def __init__(self):
                self.task = {"id": "F001"}
                self.data = {"corrections": 1, "review_corrections": 1, "red_corrections": 0, "plan_revisions": 0,
                             "autonomy": {"limit": 9}}
                self.call_limit = 9
                self.noted = 0

            def calls_made(self):
                return 8

            def planned_calls(self):
                return []

            def binding(self, diff=False):
                return {"candidate": "c1"}

            def prepare(self, write=True):
                pass

            def note_limit(self):
                self.noted += 1

        for bad in ("y", "yes", "approve", "", "\n", "0", "-1", "9", "abc", EOFError(), KeyboardInterrupt()):
            with self.subTest(bad=bad):
                flow = TrackedFlow()
                auto = main.Auto("resume F001 --auto --max-calls 9", limit=9, person=True)
                side_effect = [bad]
                with patch.object(main, "at_terminal", return_value=True), \
                        patch.object(main, "terminal_answer", side_effect=side_effect):
                    try:
                        ok = auto.extend_budget(flow, 2)
                    except (EOFError, KeyboardInterrupt) as exc:
                        self.fail(f"{type(exc).__name__} escaped extend_budget instead of pausing")
                self.assertFalse(ok)
                self.assertEqual((auto.limit, flow.call_limit, flow.noted), (9, 9, 0))
                self.assertEqual(flow.data["corrections"], 1)
                self.assertEqual(flow.data["review_corrections"], 1)
                self.assertEqual(flow.data["autonomy"]["limit"], 9)

    def _make_live_flow(self, tmp: Path):
        root = tmp.resolve()
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", root, dirs_exist_ok=True)
        (root / ".verrun/verrun.local.toml").write_text(
            "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n"
        )
        cfg = load_config(root / ".verrun/verrun.toml")
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                "priority": "P2", "title": "Calc", "imported": False, "dependencies": [],
                "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]}
        tdir = root / task["directory"]
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "SPEC.md").write_text("# F001\n")
        state = State(root / ".verrun/local/F001", task)
        state.data.update(
            stage="FINAL_REVIEW", pipeline="standard",
            refinement={"outcome": "ready", "risk": "security", "verification": "green",
                        "test_files": ["tests/test_calc.py"], "implementation_files": ["src/calc.py"]},
            model_calls={"planned": {"final-review": 2}, "started": {"final-review": 2}, "extra": 0},
            edits={"src/calc.py": "x = 1\n"},
            baseline={"commit": "a" * 40, "fingerprint": "fp-1", "manifest": {}, "untracked": []},
            task_hash="th-1",
        )
        state.data["policy_hash"] = Workflow(root, cfg, task, state, None, None).policy_hash()
        state.save()
        flow = Workflow(root, cfg, task, state, None, None)
        flow.prepare = lambda write=True: None
        return root, flow

    def test_ask_for_more_rechecks_binding_policy_roles_and_reservations_after_prompt(self):
        mutations = (
            "consent",
            "candidate",
            "policy",
            "baseline",
            "role",
            "reservation",
        )
        for kind in mutations:
            with self.subTest(mutation=kind), tempfile.TemporaryDirectory() as tmp:
                root, flow = self._make_live_flow(Path(tmp))
                calls = [flow.call("final-review", "security_reviewer"),
                         flow.call("final-review", "code_reviewer")]

                def confirm_and_mutate(*args, **kwargs):
                    if kind == "consent":
                        local = root / ".verrun/verrun.local.toml"
                        local.write_text(local.read_text().replace("confirmed = true", "confirmed = false"))
                    elif kind == "candidate":
                        flow.data["edits"]["src/calc.py"] = "x = 2\n"
                    elif kind == "policy":
                        flow.data["policy_hash"] = "changed-policy"
                    elif kind == "baseline":
                        flow.data["baseline"]["fingerprint"] = "fp-2"
                    elif kind == "role":
                        local = root / ".verrun/verrun.local.toml"
                        local.write_text(local.read_text() + '\n[roles.code_reviewer]\nprovider = "codex"\nmodel = "gpt-6.2-sol"\n')
                    elif kind == "reservation":
                        flow.data["model_calls"]["started"]["final-review"] = 3
                    return True

                ask = main.ask_for_more(flow)
                with patch.object(main, "model_confirm", side_effect=confirm_and_mutate):
                    with self.assertRaises(Blocked):
                        ask(calls, "final review", 2)

    def test_extend_budget_rechecks_policy_roles_and_reservations_after_prompt(self):
        for kind in ("policy", "role", "reservation"):
            with self.subTest(mutation=kind), tempfile.TemporaryDirectory() as tmp:
                root, flow = self._make_live_flow(Path(tmp))
                flow.call_limit = 9
                auto = main.Auto("resume F001 --auto --max-calls 9", limit=9, person=True)

                def answer_and_mutate(prompt):
                    if kind == "policy":
                        flow.data["policy_hash"] = "changed-policy"
                    elif kind == "role":
                        local = root / ".verrun/verrun.local.toml"
                        local.write_text(local.read_text() + '\n[roles.code_reviewer]\nprovider = "codex"\nmodel = "gpt-6.2-sol"\n')
                    elif kind == "reservation":
                        flow.data["model_calls"]["started"]["final-review"] = 3
                    return "12\n"

                with patch.object(main, "at_terminal", return_value=True), \
                        patch.object(main, "terminal_answer", side_effect=answer_and_mutate):
                    with self.assertRaises(Blocked):
                        auto.extend_budget(flow, 2)
                self.assertEqual((auto.limit, flow.call_limit), (9, 9))


class AtomicReviewerGroupsTest(MixedFixture):
    """End-to-end checks with FakeProviders/FakeQuality for atomic multi-reviewer groups."""

    def granted(self, flow):
        flow.grant(flow.planned_calls())

        def more(extra, reason, approved):
            self.asks.append({"calls": list(extra), "reason": reason, "approved": approved,
                              "tests_started": self.providers.count("tests")})
            return True

        flow.more_calls = more
        return flow

    def test_sequential_plan_review_checks_whole_group_atomically(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        with redirect_stdout(StringIO()):
            flow = self.base.flow(self.base.register())
            flow.cfg["verrun"]["parallel_reviews"] = False
            flow.refine()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
            flow.grant(flow.planned_calls())
        _, error = self.drive(flow, "PLAN_REVIEW")
        self.assertIsNone(error)
        self.assertEqual(len(flow.review_roles()), 2)
        made = flow.calls_made()
        flow.call_limit = made + 1  # Room for 1 of 2 pending reviewers: must start 0 calls.
        before_reviews = self.providers.count("review")
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(self.providers.count("review"), before_reviews)
        self.assertEqual(flow.calls_made(), made)
        self.assertEqual(self.saved().get(REFUSED_BATCH, {}).get("calls"), 2)

    def test_observing_invocations_preserves_atomic_review_limits(self):
        flow = self.granted(self.start([("APPROVED", False, None)], risk="security"))
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error)
        made = flow.calls_made()
        flow.call_limit = made + 1
        with patch.object(flow, "invoke", wraps=flow.invoke) as observed:
            _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(flow.calls_made(), made)
        observed.assert_not_called()

    def test_granted_final_review_with_security_checks_whole_group_and_asks_once(self):
        # 1. Room for 1 of 2 final reviews: must start 0 calls and record refused_batch calls=2.
        flow = self.granted(self.start([("APPROVED", False, None)], risk="security"))
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error)
        made = flow.calls_made()
        flow.call_limit = made + 1
        before_final = self.providers.count("final-review")
        _, error = self.drive(flow)
        self.assertIsInstance(error, LimitReached)
        self.assertEqual(self.providers.count("final-review"), before_final)
        self.assertEqual(flow.calls_made(), made)
        self.assertEqual(self.saved().get(REFUSED_BATCH, {}).get("calls"), 2)

        # 2. When both final reviews exceed the initial grant, ask ONCE for both, never twice.
        flow.call_limit = None
        flow.data["model_calls"]["planned"]["final-review"] = 0
        flow.state.save()
        self.asks.clear()
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(len(self.asks), 1, "one owner decision covers both final reviews")
        self.assertEqual([c["stage"] for c in self.asks[0]["calls"]], ["final-review", "final-review"])
        self.assertEqual(self.providers.count("final-review") - before_final, 2)

    def test_end_to_end_parallel_review_extra_calls_one_decision_no_repeated_steps(self):
        asked = []
        flow = self.granted(self.start([("APPROVED", False, None)], risk="security"))
        _, error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error)
        flow.data["model_calls"]["planned"]["final-review"] = 0
        flow.state.save()
        made_before = flow.calls_made()

        def record_ask(calls, reason, approved):
            asked.append({"count": len(calls), "stages": [c["stage"] for c in calls], "reason": reason})
            return True

        flow.more_calls = record_ask
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0]["count"], 2)
        self.assertEqual(asked[0]["stages"], ["final-review", "final-review"])
        self.assertEqual(flow.calls_made(), made_before + 2)
        # Re-driving after completion repeats zero calls and asks zero questions.
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertTrue(flow.approve("final", self.base.fixture.confirm))
        self.assertEqual(flow.calls_made(), made_before + 2)
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
