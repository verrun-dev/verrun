"""The --retry-agent advice survives a change of how Verrun is started.

A stop note keeps the command as it was shown when the task stopped: ./verrun, verrun or a quoted engine path.
The next step accepts any one launcher there, checks the rest exactly and builds its own command from today's
launcher. The flows are synthetic: no repository, provider or model, and no saved command is ever run.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import cli as launcher
from verrun import views
from verrun.workflow import Workflow

OLD = ("./verrun", "verrun", "/opt/verrun-1/verrun", "'/Users/a/old engines/v 1/verrun'", '"/old engines/verrun"')
ONLY_YOU = "Only you can correct the specification and approve the baseline again"


def wrong_lines(asks, started="./verrun"):
    """The engine's stop for a writer that calls approved test lines wrong, with the command it showed then."""
    return ("The implementation writer says that a change of existing test lines approved with the scope is wrong "
            "(test_x). Read a.md. Nobody changes those lines but you: correct them in tasks/F001.md and run "
            f"{started} approve F001 --baseline, or {asks} to ask the writer again.")


def no_progress(asks):
    """The engine's own note for a repeated refused proposal, with the command it showed then."""
    flow = SimpleNamespace(task={"id": "F001"}, root=Path("/r"), spec_path=Path("/r/tasks/F001.md"))
    note = Workflow.no_progress(flow, "the implementation writer sent the same refused edits again. Bad hunk.", True)
    shown = f"{launcher.cli()} resume F001 --retry-agent"
    assert note.count(shown) == 1, note
    return note.replace(shown, asks)


def commands(note, stage="IMPLEMENTATION"):
    data = {"stage": "BLOCKED", "resume_stage": stage, "events": [{"from": stage, "to": "BLOCKED", "note": note}]}
    flow = SimpleNamespace(task={"id": "F001"}, data=data, recheck_refusal=lambda: None)
    return views.following(flow, None)


class RetryLauncher(unittest.TestCase):
    def setUp(self):
        self.addCleanup(launcher.use, launcher.cli())

    def test_an_older_launcher_still_gets_the_fresh_answer_built_from_todays(self):
        for now in ("./verrun", "verrun", "'/new engines/verrun'"):
            launcher.use(now)
            for old in OLD:
                asks = f"{old} resume F001 --retry-agent"
                with self.subTest(now=now, old=old):
                    answer = commands(wrong_lines(asks, old))
                    self.assertEqual(answer["commands"], [f"{now} resume F001 --retry-agent"])
                    self.assertIn(ONLY_YOU, answer["text"])
                    for stage in ("IMPLEMENTATION", "TEST_IMPLEMENTATION"):
                        self.assertEqual(commands(no_progress(asks), stage)["commands"],
                                         [f"{now} resume F001 --retry-agent"])

    def test_anything_but_one_launcher_and_the_exact_arguments_keeps_the_plain_resume(self):
        bad = ("verrun resume F002 --retry-agent",                      # another task
               "verrun resume F0011 --retry-agent",
               "verrun resume F001 --retry-agent --auto",              # more flags
               "verrun resume F001 --provider x --retry-agent",
               "verrun resume F001",
               "verrun approve F001 --retry-agent",
               "'/old engines/verrun resume F001 --retry-agent",       # unfinished quote
               "/old engines/verrun resume F001 --retry-agent",        # two words where one launcher belongs
               "env verrun resume F001 --retry-agent",
               "verrun; rm -rf x resume F001 --retry-agent",
               "'' resume F001 --retry-agent",                         # no launcher at all
               " resume F001 --retry-agent",
               "--x resume F001 --retry-agent",
               "verrun\n resume F001 --retry-agent",
               "ver\nrun resume F001 --retry-agent",
               "verrun  resume F001 --retry-agent")
        for asks in bad:
            for note in (wrong_lines(asks), no_progress(asks)):
                with self.subTest(asks=asks, note=note[:12]):
                    self.assertEqual(commands(note)["commands"], ["./verrun resume F001"])

    def test_the_stage_and_the_engines_wording_still_decide(self):
        asks = "verrun resume F001 --retry-agent"
        cases = ((wrong_lines(asks), "TEST_IMPLEMENTATION"), (wrong_lines(asks) + " More.", "IMPLEMENTATION"),
                 ("The reviewer quoted: " + wrong_lines(asks), "IMPLEMENTATION"),
                 (wrong_lines(asks).replace(" to ask the writer again.", "."), "IMPLEMENTATION"),
                 (no_progress(asks), "GREEN_VERIFICATION"), ("The reviewer quoted: " + no_progress(asks), "IMPLEMENTATION"),
                 (no_progress(asks).replace(". To change what is asked for, edit ", ". Edit "), "IMPLEMENTATION"),
                 (no_progress(asks).replace("would only repeat it", "repeats it"), "IMPLEMENTATION"))
        for note, stage in cases:
            with self.subTest(note=note[:40], stage=stage):
                self.assertEqual(commands(note, stage)["commands"], ["./verrun resume F001"])

    def test_a_saved_command_is_never_shown(self):
        old = "'/Users/a/old engines/v 1/verrun'"
        for note in (wrong_lines(f"{old} resume F001 --retry-agent", old), no_progress(f"{old} resume F001 --retry-agent")):
            answer = commands(note)
            self.assertNotIn("old engines", answer["text"] + " ".join(answer["commands"]))


if __name__ == "__main__":
    unittest.main()
