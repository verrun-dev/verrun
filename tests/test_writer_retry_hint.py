"""The next step after a writer's saved answer stopped the task names --retry-agent.

A plain resume would replay the saved answer and stop in the same place. The stop notes are the engine's own:
Workflow.empty_correction_stop and the stop for an implementation report that names none of the failing tests.
The flows are synthetic: no repository, no provider and no model.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views
from verrun.cli import cli
from verrun.core import Blocked
from verrun.workflow import Workflow

PLAIN = f"{cli()} resume F001"
RETRY = f"{cli()} resume F001 --retry-agent"
RECHECK = f"{cli()} resume F001 --recheck"
UNNAMED = ("The implementation writer changed nothing and its report names none of the failing tests (test_x). "
           "Read a.md. A resume replays this saved answer: add --retry-agent to ask again.")
MARKER = {"candidate": "same"}


def empty_stop(stage="correct", marker=None):
    """The engine's own note for a writer that proposed no file changes."""
    data = {"green_correction": marker} if marker else {}
    return Workflow.empty_correction_stop(SimpleNamespace(data=data), "a.md", stage)


def blocked(note, resume_stage="IMPLEMENTATION", refusal=None, **more):
    """A task that stopped at a writer stage with this note. refusal: what recheck_refusal answers or raises."""
    def recheck_refusal():
        if isinstance(refusal, Exception):
            raise refusal
        return refusal

    data = {"stage": "BLOCKED", "resume_stage": resume_stage,
            "events": [{"from": resume_stage, "to": "BLOCKED", "note": note}], **more}
    return SimpleNamespace(task={"id": "F001"}, data=data, recheck_refusal=recheck_refusal)


def commands(flow):
    return views.following(flow, None)["commands"]


class WriterRetryHint(unittest.TestCase):
    def test_empty_answer_asks_the_writer_again(self):
        for stage, note in (("IMPLEMENTATION", empty_stop()), ("TEST_IMPLEMENTATION", empty_stop("tests"))):
            with self.subTest(stage=stage):
                self.assertNotIn("--recheck", note)
                self.assertEqual(commands(blocked(note, stage)), [RETRY])

    def test_report_that_names_no_failing_test_asks_the_writer_again(self):
        self.assertEqual(commands(blocked(UNNAMED)), [RETRY])

    def test_automatic_run_keeps_its_flags_and_call_limit(self):
        flow = blocked(UNNAMED)
        flow.auto_flags = lambda: ["--auto", "--max-calls", "12"]
        self.assertEqual(commands(flow), [RETRY + " --auto --max-calls 12"])

    def test_recheck_comes_first_when_the_stop_offers_it_and_it_can_run(self):
        note = empty_stop(marker=MARKER)
        self.assertIn("--recheck", note)
        self.assertEqual(commands(blocked(note, green_correction=MARKER)), [RECHECK, RETRY])

    def test_recheck_that_cannot_run_is_left_out(self):
        note = empty_stop(marker=MARKER)
        for refusal in ("--recheck builds the candidate the failed checks saw, and the candidate has changed since.",
                        Blocked("The candidate cannot be read")):
            with self.subTest(refusal=refusal):
                self.assertEqual(commands(blocked(note, refusal=refusal, green_correction=MARKER)), [RETRY])

    def test_recheck_is_not_offered_when_the_stop_does_not_offer_it(self):
        # recheck_refusal alone decides nothing: the stop itself must offer --recheck.
        self.assertEqual(commands(blocked(UNNAMED, green_correction=MARKER)), [RETRY])

    def test_another_stop_keeps_the_plain_resume(self):
        self.assertEqual(commands(blocked("The build check 'tests' could not start")), [PLAIN])

    def test_quoted_stop_behind_another_text_gives_no_retry_advice(self):
        for stop in (empty_stop(), empty_stop(marker=MARKER), UNNAMED):
            with self.subTest(stop=stop):
                note = f"The reviewer quoted an earlier stop: {stop}"
                self.assertEqual(commands(blocked(note, green_correction=MARKER)), [PLAIN])

    def test_pending_scope_keeps_priority(self):
        flow = blocked(empty_stop(marker=MARKER), green_correction=MARKER, pending_scope={"files": ["src/a.py"]})
        self.assertEqual(commands(flow), [f"{cli()} approve F001", PLAIN])


if __name__ == "__main__":
    unittest.main()
