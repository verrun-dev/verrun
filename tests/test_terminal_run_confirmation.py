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
