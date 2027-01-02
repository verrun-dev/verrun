"""Damaged yes input must never issue a permit or start a model without a fresh answer."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.cli_commands import automatic_run
from verrun.core import Blocked, load_config
from verrun.features import confirmation, funnel


class RunConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / "fixtures/python-project"
        self.cfg = load_config(self.root / ".verrun/verrun.toml")

    def permit(self, ask, *, terminal=True):
        flow = SimpleNamespace(root=self.root, cfg=self.cfg, task={"id": "F001"}, calls_made=lambda: 0,
                               quality=SimpleNamespace(execution=SimpleNamespace(mode="local"), permit=None))
        run = automatic_run.AutomaticRun("resume F001 --auto", person=True)
        allowed = run.allow_builds(flow, ask=ask, at_terminal=lambda: terminal, say=Mock(),
                                   shared_path=".verrun/verrun.toml", run_id_factory=lambda: "pilot",
                                   resume_command=lambda: "verrun resume F001 --auto")
        self.assertEqual(allowed, flow.quality.permit is not None)
        return allowed

    def test_ctrl_a_before_yes_repeats_the_same_decision_once(self):
        for answer in ("\x01y\n", "^AYes\n", "\x01APPROVE\n"):
            with self.subTest(answer=answer):
                ask = Mock(side_effect=[answer, "yes\n"])
                self.assertTrue(self.permit(ask))
                first, second = [call.args[0] for call in ask.call_args_list]
                self.assertIn("Ctrl-A", second)
                self.assertNotIn(answer.strip(), second)
                self.assertTrue(second.endswith(first))

    def test_no_permit_when_the_new_answer_is_missing_negative_or_damaged(self):
        for retry in ("", "\n", "n", "no", "^Ay", "\x01yes", Blocked("lost terminal")):
            with self.subTest(retry=retry):
                ask = Mock(side_effect=["\x01y", retry])
                self.assertFalse(self.permit(ask))
                self.assertEqual(ask.call_count, 2)

    def test_ordinary_declines_and_other_corruption_are_final(self):
        for answer in ("", "\n", "n", "maybe", "\x01n", "^A", "^Ay!", "\x01\x01y", "\x1by", "y\x01"):
            with self.subTest(answer=answer):
                ask = Mock(side_effect=[answer, "y"])
                self.assertFalse(self.permit(ask))
                ask.assert_called_once()
        ask = Mock()
        self.assertFalse(self.permit(ask, terminal=False))
        ask.assert_not_called()

    def test_planning_can_be_declined_after_damaged_input_without_provider_use(self):
        args = SimpleNamespace(kind="feature", description="Add a list", compose=True, subscription_only=True)
        ask = Mock(side_effect=["^Ay", "n"])
        with patch.object(funnel, "_source", return_value={"commit": "base"}), \
                patch.object(funnel, "Providers") as provider, self.assertRaisesRegex(Blocked, "Declined"):
            funnel.try_run(self.root, self.cfg, self.root / ".verrun/local", args, "feature", command=None, ask=ask)
        self.assertEqual(ask.call_count, 2)
        provider.return_value.ready.assert_not_called()
        provider.return_value.invoke.assert_not_called()

    def test_managed_start_and_resume_require_the_new_yes(self):
        part = dict(id="F001", title="A list", requirements=["R1"], implementation_files=[], test_files=[])
        for resume in (False, True):
            ask = Mock(side_effect=["\x01yes", "y"])
            confirmation.confirm(ask, self.cfg, "feature-012345abcdef", [part], None, kind="feature", resume=resume)
            self.assertEqual(ask.call_count, 2)

    def budget_permit(self, answer, *, limit=9, used=2, terminal=True):
        flow = SimpleNamespace(root=self.root, cfg=self.cfg, task={"id": "F001"}, calls_made=lambda: used,
                               data={"approvals": {}}, planned=lambda: False, security_review=lambda: False,
                               note_limit=Mock(), quality=SimpleNamespace(execution=SimpleNamespace(mode="local"),
                                                                        permit=None))
        run = automatic_run.AutomaticRun("resume F001 --auto", limit=limit, person=True)
        run.attach_advice(flow)
        flow.call_limit = run.budget(flow)
        ask = Mock(return_value=answer)
        granted = run.allow_builds(flow, ask=ask, at_terminal=Mock(side_effect=[True, terminal]), say=Mock(),
                                   shared_path="settings", run_id_factory=lambda: "run", resume_command=lambda: "resume")
        self.assertEqual(granted, flow.quality.permit is not None)
        return run, flow, ask.call_args.args[0]

    def test_explicit_lower_total_reaches_budget_gate_and_resume_advice(self):
        run, flow, question = self.budget_permit("y 7\n")
        self.assertIn("y 7", question)
        self.assertIsNotNone(run.permit)
        self.assertEqual(flow.call_limit, 7)
        flow.note_limit.assert_called_once_with(lowered=True)
        self.assertTrue(run.within(flow, planned=[{}] * 5))
        self.assertFalse(run.within(flow, planned=[{}] * 6))
        self.assertEqual(flow.auto_flags(), ["--auto", "--max-calls", "7"])
        self.assertFalse(automatic_run.confirm_run(lambda _: "y 7", "Start a plan?"))

    def test_cap_can_only_lower_current_limit_with_an_unambiguous_yes(self):
        for answer in ("7", "y7", "yes 7", "y 0", "y 2", "y 9", "y 10", "y +7", "y 07", "y ７",
                       "y 7\n8", "y 7.0", "y 7 8", "y\t7", "y 7\x01", "y " + "1" * 5000):
            with self.subTest(answer=answer[:20]):
                run, flow, _ = self.budget_permit(answer)
                self.assertIsNone(run.permit)
                self.assertEqual((run.limit, flow.call_limit), (9, 9))
                flow.note_limit.assert_not_called()
        run, flow, _ = self.budget_permit("y 7", terminal=False)
        self.assertIsNone(run.permit)
        self.assertEqual((run.limit, flow.call_limit), (9, 9))
        flow.note_limit.assert_not_called()

    def test_lowered_cap_follows_smaller_defaults_and_can_be_explicitly_extended(self):
        run, flow, _ = self.budget_permit("y 45", limit=None)
        self.assertEqual(flow.call_limit, 45)
        flow.data["refinement"] = {"verification": "red", "test_files": ["tests/test_a.py"]}
        flow.call_limit = run.budget(flow)
        self.assertEqual(flow.call_limit, 34)
        self.assertEqual(flow.auto_flags(), ["--auto", "--max-calls", "34"])
        flow.planned_calls = lambda: []
        flow.binding = lambda diff: {}
        flow.prepare = Mock()
        self.assertTrue(run.extend_budget(flow, 35, ask=lambda _: "40", at_terminal=lambda: True))
        self.assertEqual((run.budget(flow), flow.call_limit), (40, 40))

    def test_combined_plan_and_first_local_build_cap_stays_with_that_part(self):
        from verrun.features import local_checks
        batch = SimpleNamespace(root=self.root, cfg=self.cfg, local=self.root / ".verrun/local", pin="pin")
        ask = Mock(return_value="y 7")
        checks = local_checks.confirm(ask, batch, ("F001", "F002"), 57, "Start the plan?", "GREEN")
        self.assertIn("y 7", ask.call_args.args[0])
        first = automatic_run.AutomaticRun("feature", person=True)
        second = automatic_run.AutomaticRun("feature", person=True)
        checks.bind(batch, "F001", first)
        checks.bind(batch, "F002", second)
        self.assertIsNotNone(first.permit)
        self.assertEqual(first.limit, 7)
        self.assertIsNone(second.permit)
        self.assertIsNone(second.limit)

    def test_ctrl_a_before_a_lower_total_requires_one_fresh_build_answer(self):
        for prefix in ("\x01", "^A"):
            for fresh, expected in (("y 6", (True, 6)), ("n", (False, None)), ("^Ay 7", (False, None))):
                with self.subTest(prefix=prefix, fresh=fresh):
                    ask = Mock(side_effect=[prefix + "y 7", fresh])
                    self.assertEqual(automatic_run.confirm_build(ask, "Build?", used=2, limit=9), expected)
                    self.assertEqual(ask.call_count, 2)
        ask = Mock(return_value="\x01y 7")
        self.assertFalse(automatic_run.confirm_run(ask, "Approve?"))
        self.assertEqual(ask.call_count, 1)
