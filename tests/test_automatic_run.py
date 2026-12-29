"""Direct tests for cli_commands.automatic_run and its CLI boundary in main.py."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main
from verrun.cli_commands import automatic_run as ar
from verrun.core import Blocked


class FakeFlow:
    def __init__(self, *, made=10, planned=2, limit=12, risk="low", updates=(), planned_pipe=False,
                 security=False, refinement=None, candidate="cand-1"):
        self.task = {"id": "F001", "kind": "feature"}
        self.root = Path(__file__).parent / "fixtures/python-project"
        self.cfg = {"verrun": {"interactive": True}, "quality": {"checks": [{"name": "UNITTEST"}]}}
        self.data = {"refinement": refinement if refinement is not None else {
            "risk": risk, "verification": "red",
            "test_files": ["tests/test_a.py"], "implementation_files": ["src/a.py"],
        }}
        self.call_limit = limit
        self._made = made
        self._planned = planned
        self._updates = list(updates)
        self._planned_pipe = planned_pipe
        self._security = security
        self._candidate = candidate
        self.noted = 0
        self.prepared = []

    def calls_made(self):
        return self._made

    def planned_calls(self):
        return [{}] * self._planned

    def test_updates(self):
        return list(self._updates)

    def planned(self):
        return self._planned_pipe

    def security_review(self):
        return self._security

    def scope_warning(self):
        return None

    def binding(self, diff=False):
        return {"candidate": self._candidate}

    def prepare(self, write=True):
        self.prepared.append(write)

    def note_limit(self):
        self.noted += 1


class AutomaticRunTest(unittest.TestCase):
    def test_affirmative_defaults_to_no_on_enter_and_unknown_input(self):
        for yes in ("y", "Y", "yes", " YES ", "approve", "Approve"):
            with self.subTest(yes=yes):
                self.assertTrue(ar.affirmative(yes))
        for no in ("", "\n", "   ", "n", "no", "maybe", "yess", "c", "commit"):
            with self.subTest(no=no):
                self.assertFalse(ar.affirmative(no))

    def test_can_confirm_interruption_enforces_m6_boundary(self):
        self.assertTrue(ar.can_confirm_interruption(at_terminal=True, auto_person=None, interactive=True))
        self.assertTrue(ar.can_confirm_interruption(at_terminal=True, auto_person=True, interactive=False))
        self.assertFalse(ar.can_confirm_interruption(at_terminal=False, auto_person=None, interactive=True))
        self.assertFalse(ar.can_confirm_interruption(at_terminal=False, auto_person=True, interactive=True))
        self.assertFalse(ar.can_confirm_interruption(at_terminal=True, auto_person=False, interactive=True))
        self.assertFalse(ar.can_confirm_interruption(at_terminal=True, auto_person=None, interactive=False))

    def test_budget_within_equal_ceiling_and_one_over(self):
        flow = FakeFlow(made=10, planned=2, limit=12)
        run = ar.AutomaticRun("verrun resume F001 --auto --max-calls 12", limit=12, person=True)
        # Exactly at ceiling: allowed.
        self.assertTrue(run.within(flow, extra=0))
        # One over ceiling: refused.
        self.assertFalse(run.within(flow, extra=1))

        # Default budgets are worst-case M within correction limits (k=2, red route).
        self.assertEqual(ar.budget_for(None, None, planned=False, security_review=False), 57)
        self.assertEqual(ar.budget_for(None, {"test_files": ["t.py"], "implementation_files": ["a.py"]},
                                       planned=False, security_review=False), 34)
        self.assertEqual(ar.budget_for(None, {"test_files": ["t.py"], "implementation_files": ["a.py"]},
                                       planned=True, security_review=False), 47)
        self.assertEqual(ar.budget_for(None, {"test_files": ["t1.py", "t2.py"],
                                              "implementation_files": ["a.py", "b.py"]},
                                       planned=False, security_review=False), 34)
        self.assertEqual(ar.budget_for(None, {"test_files": ["t.py"], "implementation_files": ["a.py"]},
                                       planned=True, security_review=True), 55)
        # Explicit limit always wins.
        self.assertEqual(ar.budget_for(7, {"test_files": ["t.py"], "implementation_files": ["a.py"]},
                                       planned=True, security_review=True), 7)

    def test_budget_extension_equal_ceiling_retry_and_pause(self):
        # Equal to current (12 < 15): pauses immediately, no retry.
        self.assertEqual(ar.budget_extension_decision("12", current=12, required=15), ("pause", None))
        # Empty / Enter: pauses immediately.
        self.assertEqual(ar.budget_extension_decision("", current=12, required=15), ("pause", None))
        self.assertEqual(ar.budget_extension_decision("\n", current=12, required=15), ("pause", None))
        # Above current (14 > 12) but one below required (14 < 15): one retry.
        self.assertEqual(ar.budget_extension_decision("14", current=12, required=15, retried=False), ("retry", 14))
        # Same insufficient answer on retry: pause.
        self.assertEqual(ar.budget_extension_decision("14", current=12, required=15, retried=True), ("pause", None))
        # Exact required boundary (15 == 15): accept.
        self.assertEqual(ar.budget_extension_decision("15", current=12, required=15, retried=True), ("accept", 15))
        # Non-ASCII, negative, float, or oversized string: pause.
        for bad in ("-15", "15.0", "1" * 10, "十五", "abc"):
            with self.subTest(bad=bad):
                self.assertEqual(ar.budget_extension_decision(bad, current=12, required=15), ("pause", None))

    def test_missing_terminal_and_blocked_prompt_never_grant_budget_or_builds(self):
        flow = FakeFlow(made=10, planned=2, limit=12)
        unattended = ar.AutomaticRun("run --auto", limit=12, person=False)
        self.assertFalse(unattended.extend_budget(flow, 3, ask=lambda _: "20", at_terminal=lambda: True))
        self.assertEqual((unattended.limit, flow.noted), (12, 0))

        attended = ar.AutomaticRun("run --auto", limit=12, person=True)
        self.assertFalse(attended.extend_budget(flow, 3, ask=lambda _: "20", at_terminal=lambda: False))
        self.assertEqual((attended.limit, flow.noted), (12, 0))

        def no_tty(_):
            raise Blocked("no terminal")

        self.assertFalse(attended.extend_budget(flow, 3, ask=no_tty, at_terminal=lambda: True))
        self.assertEqual((attended.limit, flow.noted), (12, 0))

        # Retry flow: 14 prompts once more with minimum 15, then 15 accepts.
        prompts = []
        answers = iter(["14", "15"])
        ok = attended.extend_budget(
            flow, 3, ask=lambda p: (prompts.append(p), next(answers))[1], at_terminal=lambda: True,
        )
        self.assertTrue(ok)
        self.assertEqual(len(prompts), 2)
        self.assertIn("14 is too low", prompts[1])
        self.assertEqual((attended.limit, flow.call_limit, flow.noted), (15, 15, 1))

    def test_failed_extension_callback_is_never_invoked_twice(self):
        flow = FakeFlow(made=10, planned=2, limit=12)
        run = ar.AutomaticRun("run --auto --max-calls 12", limit=12, person=True)
        with patch.object(run, "extend_budget", side_effect=TypeError("failed after prompt")) as extend:
            answer = run.more(flow, extend=extend, say=lambda text: None)
            with self.assertRaisesRegex(TypeError, "failed after prompt"):
                answer([{"stage": "correct"}], "fix", 12)
            extend.assert_called_once()

    def test_limit_reduced_during_question_is_not_overwritten(self):
        flow = FakeFlow(limit=12)
        run = ar.AutomaticRun("run --auto --max-calls 12", limit=12, person=True)

        def change_limit(prompt):
            flow.call_limit = 11
            return "16"

        with self.assertRaises(Blocked):
            run.extend_budget(flow, 3, ask=change_limit, at_terminal=lambda: True)
        self.assertEqual((run.limit, flow.call_limit, flow.noted), (12, 11, 0))

    def test_more_batch_logs_and_only_extends_when_over_limit(self):
        flow = FakeFlow(made=10, planned=2, limit=15)
        said, extended = [], []
        run = ar.AutomaticRun("run --auto --max-calls 15", limit=15, person=True)
        answer = run.more(flow, extend=lambda f, n, *, reason: extended.append(n) or False, say=said.append)
        # Exactly fitting (12 + 3 == 15): allowed without calling extend.
        self.assertTrue(answer([{}, {}, {}], "fix", 12))
        self.assertEqual(extended, [])
        self.assertIn("allowed within the limit of 15", said[-1])
        # One over (12 + 4 == 16): calls extend.
        self.assertFalse(answer([{}, {}, {}, {}], "fix", 12))
        self.assertEqual(extended, [4])
        self.assertIn("not allowed within the limit of 15", said[-1])

    def test_claude_and_permission_helpers_and_main_auto_subclass(self):
        cfg = {"verrun": {"subscription_confirmed": False, "claude_authorized": False}}
        args = SimpleNamespace(subscription_only=True, authorize_claude=False)
        self.assertEqual(ar.permissions(cfg, args), (True, False))

        flow = SimpleNamespace(providers=SimpleNamespace(claude=False))
        calls = [{"provider": "codex", "role": "developer"}, {"provider": "claude", "role": "code_reviewer"}]
        self.assertEqual(ar.claude_unauthorized(flow, calls), ["code_reviewer"])
        self.assertIn("code_reviewer", ar.claude_reason(["code_reviewer"]))
        self.assertIn("also authorizes", ar.claude_note(["code_reviewer"]))

        auto = main.Auto("resume F001 --auto --max-calls 12", limit=12, person=False)
        self.assertIsInstance(auto, ar.AutomaticRun)
        self.assertEqual(auto.flags(), ["--auto", "--max-calls", "12"])
        self.assertEqual(auto.actor, "automatic · resume F001 --auto --max-calls 12")
        self.assertEqual(main.AUTO_STOPS, ar.AUTO_STOPS)
        self.assertIs(main.affirmative, ar.affirmative)

        # main.Auto.extend_budget delegates through main.at_terminal / main.terminal_answer patch points.
        f = FakeFlow(made=10, planned=2, limit=12)
        owner = main.Auto("resume F001 --auto --max-calls 12", limit=12, person=True)
        with patch.object(main, "at_terminal", return_value=True), \
                patch.object(main, "terminal_answer", return_value="15\n"):
            self.assertTrue(owner.extend_budget(f, 3))
        self.assertEqual(owner.limit, 15)


if __name__ == "__main__":
    unittest.main()
