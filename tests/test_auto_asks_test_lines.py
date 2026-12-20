"""F090: an automatic run asks the owner at the terminal to approve a change of existing test lines.

The real CLI runs with fake agents, fake build checks and a scripted terminal: no model, network or provider CLI
is used. Only the terminal answers. Without an owner there, the run stops as it did before.
"""
from io import StringIO
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run
import test_test_updates
import test_verrun
from verrun import main as app, views
from verrun.core import Blocked
from verrun.rules import OWNER

MARK = "[F090 regression]"
TYPED = test_auto_run.TYPED
AUTOMATIC = f"automatic · {TYPED}"
REASON = "the specification changes existing test lines, which a person approves"
STOP = "stopped before this approval: " + REASON
NOTICE = "You are asked here; nothing is approved without your answer."
ADDED_LINE = "+    internal companion object {"
CALLS = re.compile(r"Approving also says yes to these (\d+) model calls")


class AskedAtTheTerminal(test_auto_run.AutoRun):
    """The fixture of TerminalTest in test_test_updates.py: risk normal, Standard pipeline, one changed test line."""

    UPDATE = test_test_updates.TerminalTest.UPDATE

    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="normal", pipeline="standard", test_updates=[dict(self.UPDATE)])

    def kinds(self):
        return [kind for kind, _, _ in self.asked]

    def shown(self, text, why):
        for line in (f"1. {test_test_updates.PATH}: Requirement 2 hides it", "-    companion object {", ADDED_LINE,
                     " class T {"):
            self.assertIn(line, text, why)

    def stopped_as_today(self, code, output, stages):
        self.assertEqual((code, self.asked, self.actors(), self.stages()), (app.STOPPED, [], {}, stages), output)
        self.assertIn(STOP, output)
        self.assertIn("./verrun approve F001", output)
        self.assertNotIn(NOTICE, output, "nobody was asked")
        self.shown(output, "the owner still sees the change as a diff with its reason")
        self.assertFalse(self.committed())


class OwnerAnswersTest(AskedAtTheTerminal):
    def test_a_yes_at_the_terminal_is_the_owners_and_the_run_goes_on_to_a_commit(self):
        self.terminal, self.answer = True, True
        code, output = self.auto(*test_auto_run.NEW)
        self.assertEqual((code, self.kinds()), (0, ["baseline"]),
                         f"{MARK} the owner is asked once, at the scope, and the run ends committed: {output}")
        self.assertEqual((self.state()["stage"], self.committed()), ("COMPLETED", True), f"{MARK} {output}")
        summary = self.asked[0][2]
        self.shown(summary, f"{MARK} the question shows the exact changed lines")
        self.assertIn("Scope · ", summary)
        self.assertNotIn("You approve the plan before any code is written.", summary)
        self.assertNotIn("Any model call beyond these asks you first.", summary)
        self.assertIn(REASON, summary, f"{MARK} the question says why the owner is asked")
        self.assertIn(NOTICE, summary, f"{MARK} and that nothing is approved without an answer")
        self.assertGreater(summary.index(NOTICE), summary.index(ADDED_LINE), f"{MARK} the notice comes after the diff")
        actors = self.actors()
        self.assertEqual(actors, {"baseline": OWNER, "plan": AUTOMATIC, "final": AUTOMATIC},
                         f"{MARK} the scope is the owner's, plan and final are the automatic run's")
        self.assertFalse(actors["baseline"].startswith("automatic"), f"{MARK} never stored as the automatic run")
        self.assertEqual(output.count("Automatically, by"), 2, f"{MARK} only plan and final were automatic")
        self.assertNotIn("stopped before this approval", output, f"{MARK} the run did not stop")
        self.assertEqual(self.model_questions, [], f"{MARK} no model call was asked about separately")
        self.assertRegex(summary, CALLS, f"{MARK} the scope names the calls it also says yes to")
        shown = int(CALLS.search(summary).group(1))
        calls = self.state()["model_calls"]
        self.assertEqual(sum(calls["planned"].values()), shown, f"{MARK} the calls that were shown are granted")
        self.assertEqual(calls["extra"], 0, f"{MARK} and no call beyond them was bought")
        self.assertLessEqual(len(self.stages()) - 1, shown, f"{MARK} the refinement plus at most the shown calls")
        self.assertIn("asked of the owner at a terminal", output, f"{MARK} the first line says where the owner is asked")

    def test_any_other_answer_approves_nothing_and_names_approve(self):
        self.terminal, self.answer = True, False
        code, output = self.auto(*test_auto_run.NEW)
        self.assertEqual(self.kinds(), ["baseline"], f"{MARK} the owner was asked at the scope: {output}")
        self.assertEqual((code, self.actors(), self.stages()), (app.STOPPED, {}, ["refine"]),
                         f"{MARK} nothing was approved or started: {output}")
        self.assertEqual(self.flow().data["stage"], "REFINED", f"{MARK} the task stays at its scope approval")
        self.assertIn("Not approved. Nothing was changed.", output, f"{MARK} the no is said")
        self.assertIn("./verrun approve F001", output, f"{MARK} and the Next line names approve")
        self.assertIn(NOTICE, self.asked[0][2], f"{MARK} the owner was told why they were asked")
        self.assertNotIn("stopped before this approval", output, f"{MARK} it was a question, not a refusal")
        self.assertNotIn("Automatically, by", output, f"{MARK} nothing was approved automatically")
        self.assertFalse(self.committed(), f"{MARK} nothing was committed")

    def test_risk_deep_with_changed_lines_is_still_asked_at_every_approval(self):
        # Behaviour that stays: a task of risk deep keeps its own question at the scope, the plan and the result.
        self.terminal, self.answer = True, "commit"
        self.providers.detail.update(risk="deep")
        code, output = self.auto(*test_auto_run.NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(self.kinds(), ["baseline", "plan", "final"])
        self.assertEqual(set(self.actors().values()), {OWNER})
        self.assertIn("the task's risk is deep, which a person approves. You are asked here", output)
        self.assertNotIn("Automatically, by", output)

    def test_an_ordinary_task_at_the_terminal_is_still_answered_by_the_run(self):
        # Behaviour that stays: without changed test lines nobody is asked, also with the owner there.
        self.providers.detail.update(test_updates=[])
        self.terminal = True
        code, output = self.auto(*test_auto_run.NEW)
        self.assertEqual((code, self.asked), (0, []), output)
        self.assertEqual(self.actors(), {kind: AUTOMATIC for kind in ("baseline", "plan", "final")})


class NobodyToAskTest(AskedAtTheTerminal):
    def test_without_a_terminal_the_run_stops_as_today(self):
        self.registered()
        self.terminal, self.answer = False, True
        # Standard input is not the terminal: a yes there approves nothing.
        with patch("sys.stdin", StringIO("y\nyes\n")):
            code, output = self.auto("run", "F001", "--auto")
        self.stopped_as_today(code, output, [])

    def test_interactive_false_keeps_the_stop_at_a_terminal(self):
        self.registered()
        local = self.root / ".verrun/verrun.local.toml"
        local.write_text((local.read_text() if local.exists() else "") + "\n[verrun]\ninteractive = false\n")
        self.terminal, self.answer = True, True
        code, output = self.auto("run", "F001", "--auto")
        self.stopped_as_today(code, output, [])

    def test_a_setting_that_says_interactive_does_not_answer_without_a_terminal(self):
        self.registered()
        local = self.root / ".verrun/verrun.local.toml"
        local.write_text((local.read_text() if local.exists() else "") + "\n[verrun]\ninteractive = true\n")
        self.terminal, self.answer = False, True
        code, output = self.auto("run", "F001", "--auto")
        self.stopped_as_today(code, output, [])

    def test_non_interactive_keeps_the_stop_at_a_terminal(self):
        self.registered()
        self.terminal, self.answer = True, True
        code, output = self.auto("run", "F001", "--auto", "--non-interactive")
        self.stopped_as_today(code, output, [])
        self.assertEqual(self.state()["stage"], "REFINED")

    def test_the_interactive_flag_cannot_be_combined_with_auto(self):
        self.registered()
        self.terminal, self.answer = True, True
        with self.assertRaises(SystemExit) as rejected:
            self.auto("run", "F001", "--auto", "--interactive")
        self.assertEqual(rejected.exception.code, 2)
        self.assertIn("not allowed with argument --interactive", self.err.getvalue())
        self.assertEqual(self.asked, [])
        self.assertEqual(self.actors(), {})


class OtherStopsStayTest(AskedAtTheTerminal):
    def test_lines_that_cannot_be_shown_are_asked_of_nobody(self):
        self.registered()
        self.terminal, self.answer = True, True
        with patch.object(views, "test_update_lines", side_effect=Blocked("synthetic: not shown")):
            code, output = self.auto("run", "F001", "--auto")
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual((self.asked, self.actors(), self.stages()), ([], {}, []), output)
        self.assertIn("could not be shown, so they cannot be approved", output)
        self.assertFalse(self.committed())

    def test_a_new_source_baseline_is_still_never_approved_by_the_run(self):
        self.registered()
        self.ok("approve", "F001")
        (self.root / test_verrun.PROD_PATH).write_text("the owner went on working\n")
        self.asked.clear()
        self.terminal, self.answer = True, True
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.asked, self.stages(), self.committed()), (app.STOPPED, [], [], False), output)
        self.assertEqual(self.actors(), {}, "no approval replaced the one the change invalidated")
        self.assertIn("approve F001 --baseline", output)

    def test_a_call_limit_that_is_too_low_still_stops_the_run(self):
        for limit in ("2", "5"):
            with self.subTest(limit=limit):
                self.setUp()
                self.terminal, self.answer = True, True
                code, output = self.auto(*test_auto_run.NEW, "--max-calls", limit)
                self.assertEqual((code, self.asked, self.actors(), self.stages()), (app.STOPPED, [], {}, ["refine"]),
                                 output)
                self.assertIn("this command allows (--max-calls)", output,
                              f"{MARK} only the test-lines reason gives way; the call limit still stops the run")
                self.assertNotIn(NOTICE, output)
                self.assertFalse(self.committed())


class WordingTest(unittest.TestCase):
    def test_the_help_and_the_first_line_say_where_the_owner_is_asked(self):
        self.assertIn("asked of the owner at a terminal", app.AUTO_STOPS, f"{MARK} the line printed at the start")
        self.assertIn("asked of the owner at a terminal", app.AUTO_HELP, f"{MARK} the help of --auto")
        self.assertIn("stops the run elsewhere", app.AUTO_HELP, f"{MARK} and that it stops elsewhere")


if __name__ == "__main__":
    unittest.main()
