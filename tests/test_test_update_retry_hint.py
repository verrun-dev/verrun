"""The next step names --retry-agent when a plain resume would only repeat a saved or refused answer.

Three stops of the engine: a refinement whose change of existing test lines was refused, an implementation writer
that calls the approved test lines wrong, and a writer that sent the same refused proposal again. The command is
built from the task, never copied from the note. The flows are synthetic: no repository, provider or model.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views
from verrun.cli import cli
from verrun.workflow import Workflow

PLAIN = f"{cli()} resume F001"
RETRY = PLAIN + " --retry-agent"
AUTO = ["--auto", "--max-calls", "12"]
REPLAYS = "A resume replays this saved answer: add --retry-agent to ask again"
REFUSED_UPDATE = f"tests/test_a.py: phase before_red requires a marker in a failure message string literal. {REPLAYS}"
EMPTY = f"The writer proposed no file changes; its reasons are in a.md. {REPLAYS}"
MARKER = {"candidate": "same"}


def wrong_lines(task="F001"):
    """The engine's stop for an implementation writer that calls approved test lines wrong (workflow.py)."""
    return ("The implementation writer says that a change of existing test lines approved with the scope is wrong "
            f"(test_x). Read a.md. Nobody changes those lines but you: correct them in tasks/{task}.md and run "
            f"{cli()} approve {task} --baseline, or {cli()} resume {task} --retry-agent to ask the writer again.")


def no_progress(refused=True, task="F001"):
    """The engine's own note for a repeated failure."""
    flow = SimpleNamespace(task={"id": task}, root=Path("/r"), spec_path=Path(f"/r/tasks/{task}.md"))
    return Workflow.no_progress(flow, "the implementation writer sent the same refused edits again. Bad hunk.", refused)


def blocked(note, resume_stage="IMPLEMENTATION", auto=False, **more):
    data = {"stage": "BLOCKED", "resume_stage": resume_stage,
            "events": [{"from": resume_stage, "to": "BLOCKED", "note": note}], **more}
    flow = SimpleNamespace(task={"id": "F001"}, data=data, recheck_refusal=lambda: None)
    if auto:
        flow.auto_flags = lambda: AUTO
    return flow


def step(flow, attention=None):
    return views.following(flow, attention)


def commands(flow, attention=None):
    return step(flow, attention)["commands"]


class TestUpdateRetryHint(unittest.TestCase):
    def test_refused_test_update_asks_the_refiner_again(self):
        self.assertEqual(commands(blocked(REFUSED_UPDATE, "REFINING")), [RETRY])
        self.assertEqual(commands(blocked(REFUSED_UPDATE, "REFINING", auto=True)), [" ".join([RETRY, *AUTO])])

    def test_refining_needs_the_exact_ending(self):
        for note in (REFUSED_UPDATE + ".", f"{REFUSED_UPDATE} and more", f"tests/test_a.py{REPLAYS}",
                     "The refinement answer was not valid JSON"):
            with self.subTest(note=note):
                self.assertEqual(commands(blocked(note, "REFINING")), [PLAIN])

    def test_writer_that_calls_approved_lines_wrong(self):
        answer = step(blocked(wrong_lines(), auto=True))
        self.assertEqual(answer["commands"], [" ".join([RETRY, *AUTO])])
        self.assertIn("Only you can correct the specification and approve the baseline again", answer["text"])

    def test_approved_lines_stop_needs_stage_prefix_and_ending(self):
        note = wrong_lines()
        cases = ((note, "TEST_IMPLEMENTATION"), (f"The reviewer quoted: {note}", "IMPLEMENTATION"),
                 (note + " More.", "IMPLEMENTATION"), (wrong_lines("F002"), "IMPLEMENTATION"))
        for text, stage in cases:
            with self.subTest(text=text, stage=stage):
                self.assertEqual(commands(blocked(text, stage)), [PLAIN])

    def test_repeated_refused_proposal_asks_the_writer_again(self):
        for stage in ("IMPLEMENTATION", "TEST_IMPLEMENTATION"):
            with self.subTest(stage=stage):
                self.assertEqual(commands(blocked(no_progress(), stage)), [RETRY])
        self.assertEqual(commands(blocked(no_progress(), auto=True)), [" ".join([RETRY, *AUTO])])

    def test_other_no_progress_stops_keep_the_plain_resume(self):
        cases = ((no_progress(refused=False), "IMPLEMENTATION"), (no_progress(), "GREEN_VERIFICATION"),
                 (f"The reviewer quoted: {no_progress()}", "IMPLEMENTATION"), (no_progress(task="F002"), "IMPLEMENTATION"),
                 ("No progress: the same check failed again.", "TEST_IMPLEMENTATION"))
        for note, stage in cases:
            with self.subTest(note=note, stage=stage):
                self.assertEqual(commands(blocked(note, stage)), [PLAIN])

    def test_ordinary_build_failure_keeps_the_plain_resume(self):
        for stage in ("IMPLEMENTATION", "TEST_IMPLEMENTATION", "REFINING"):
            with self.subTest(stage=stage):
                self.assertEqual(commands(blocked("The build check 'tests' failed: 2 failures", stage)), [PLAIN])
        self.assertEqual(commands(blocked("The build check 'tests' failed", auto=True)), [" ".join([PLAIN, *AUTO])])

    def test_earlier_answers_keep_priority(self):
        approve = f"{cli()} approve F001"
        for note, stage in ((REFUSED_UPDATE, "REFINING"), (wrong_lines(), "IMPLEMENTATION"),
                            (no_progress(), "TEST_IMPLEMENTATION")):
            with self.subTest(stage=stage):
                self.assertEqual(commands(blocked(note, stage, pending_scope={"files": ["src/a.py"]})), [approve, PLAIN])
                self.assertEqual(commands(blocked(note, stage, stale=True)), [approve + " --baseline"])
                self.assertEqual(commands(blocked(note, stage), "A lock file is in the way"), [f"{cli()} status F001"])

    def test_a_stage_that_is_not_blocked_gets_no_retry_advice(self):
        flow = blocked(no_progress())
        flow.data["stage"] = "FAILED"
        self.assertEqual(commands(flow), [PLAIN])

    def test_empty_answer_still_offers_recheck_first_with_the_run_flags(self):
        note = EMPTY + ", or --recheck to build the same candidate again without a model call."
        flow = blocked(note, auto=True, green_correction=MARKER)
        self.assertEqual(commands(flow), [" ".join([PLAIN, "--recheck", *AUTO]), " ".join([RETRY, *AUTO])])
        flow.recheck_refusal = lambda: "The candidate has changed since."
        self.assertEqual(commands(flow), [" ".join([RETRY, *AUTO])])

    def test_empty_answer_without_recheck_offer_asks_the_writer_again(self):
        for stage in ("IMPLEMENTATION", "TEST_IMPLEMENTATION"):
            with self.subTest(stage=stage):
                self.assertEqual(commands(blocked(EMPTY + ".", stage, auto=True, green_correction=MARKER)),
                                 [" ".join([RETRY, *AUTO])])


if __name__ == "__main__":
    unittest.main()
