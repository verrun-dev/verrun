"""Group the controller's stop notes into fixed reasons, with synthetic notes only."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import intake, metrics, workflow
from verrun.core import Blocked


def reason(note):
    return metrics.stop_reason({"note": note})


BASELINE = ("UNITTEST also fails without this task's changes: the approved source does not build here, so no "
            "model was asked to correct the candidate.")
UPDATE_WAY = ". If an approved change of existing test lines is wrong, correct docs/specs/F001.md and run it again"
NEW = {
    "refinement_format": (
        "Invalid refinement title: a title is required",
        "Invalid refinement title: at most 60 characters on one line",
        "Refined specification is missing required sections (Goal, Acceptance criteria)",
    ),
    "refinement_scope": (
        "A ready specification requires concrete implementation scope",
        "Test and production scope must be separate",
        "Test and production scope must be separate: src/calc.py is not a source file in a test directory",
        "Test and production scope must be separate: notes.bin is neither a source file in a production "
        "directory nor writable documentation",
    ),
    "baseline_failed": (
        BASELINE,
        BASELINE + "\n  First failure: tests.test_calc.CalcTest.test_add\n  The build said: exit 1",
    ),
    "writer_no_changes": (
        "The writer proposed no file changes; its reasons are in runs/correct-1/report.md. A resume replays "
        "this saved answer: add --retry-agent to ask again.",
        "The implementation writer changed nothing and its report names none of the failing tests (test_add). "
        "Read runs/implement-1/report.md.",
    ),
    "review_evidence": (
        "Independent review requires more evidence. Inspect the latest local reports.",
        "Independent review requires more evidence. Inspect the latest local reports" + UPDATE_WAY,
        "Final review requires more evidence",
        "Final review requires more evidence" + UPDATE_WAY,
        "Final security review requires more evidence",
    ),
}


class StopCategoriesTest(unittest.TestCase):
    def test_each_controller_wording_gets_its_reason(self):
        for expected, notes in NEW.items():
            for note in notes:
                with self.subTest(note=note):
                    self.assertEqual(reason(note), expected)

    def test_the_wordings_are_the_ones_the_controller_raises(self):
        with self.assertRaises(Blocked) as refused:
            intake.clean_title("x" * 61)
        self.assertEqual(reason(str(refused.exception)), "refinement_format")
        with self.assertRaises(Blocked) as refused:
            intake.clean_title(None)
        self.assertEqual(reason(str(refused.exception)), "refinement_format")
        self.assertEqual(reason(workflow.EMPTY_IMPLEMENTATION), "refinement_scope")
        for note in NEW["refinement_format"][1:]:
            self.assertTrue(workflow.MISSING_SECTIONS.fullmatch(note) or workflow.TITLE_REFUSED.fullmatch(note))

    def test_earlier_reasons_are_unchanged_and_win(self):
        for note, expected in (
                ("Correction limit reached; inspect the evidence", "correction_limit"),
                ("RED assertion was not demonstrated after 2 attempts", "red_limit"),
                ("Plan revision limit reached", "plan_revision_limit"),
                ("Plan revision 2 needs approval", "plan_revision_approval"),
                ("Model call limit reached: 2 of 2 used", "model_call_limit"),
                ("Waiting for your yes to 2 extra calls", "extra_calls"),
                ("Interrupted by owner", "owner"), ("Requested from terminal", "owner"),
                ("Identity drift invalidated reviews and approvals", "baseline_changed"),
                ("src/a.py is outside the approved scope", "outside_scope"),
                ("src/a.py is not among the files of the plan", "outside_scope"),
                ("developer: quota", "quota"), ("refiner: timeout", "timeout"),
                # An older group that also fits one of the new wordings keeps the note.
                ("Test and production scope must be separate: docs/x is outside the approved scope",
                 "outside_scope"),
                ("Final review requires more evidence: quota", "quota"),
                (BASELINE + "\n  The build said: timeout", "timeout"),
                ("Correction limit reached. " + BASELINE, "correction_limit"),
        ):
            with self.subTest(note=note):
                self.assertEqual(reason(note), expected)

    def test_near_misses_stay_other(self):
        for note in (
                "private text",
                "The refiner said: Invalid refinement title: too long",
                "Refined specification is missing required sections",
                "A ready specification needs concrete implementation scope",
                "Security work requires independent adversarial tests",
                "the writer proposed no file changes; see the report",
                "The writer proposed no file changes for the other findings",
                "The implementation writer changed nothing",
                "Review requires more evidence",
                "Final review requires changes",
                "UNITTEST also fails without this task's changes",
                "The build failed\n  The build said: " + BASELINE,
        ):
            with self.subTest(note=note):
                self.assertEqual(reason(note), "other")

    def test_missing_notes_and_the_returned_values_are_fixed_labels(self):
        for note in (None, "", "   ", 5):
            self.assertEqual(reason(note), "not_recorded")
        self.assertEqual(metrics.stop_reason({}), "not_recorded")
        self.assertEqual([name for name, _ in metrics.STATIC_STOPS],
                         ["refinement_format", "refinement_scope", "writer_no_changes", "review_evidence"])
        for notes in NEW.values():
            for note in notes:
                self.assertRegex(reason(note), r"\A[a-z_]+\Z")


if __name__ == "__main__":
    unittest.main()
