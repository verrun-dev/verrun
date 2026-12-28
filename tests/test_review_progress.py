"""Final review decisions on stored values alone."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from verrun.workflow_steps import review_progress as progress


class ReviewProgressTest(unittest.TestCase):
    def setUp(self):
        self.task = {"test_files": ["test"], "implementation_files": ["code"]}
        old = {"candidate": "first", "findings": ["boundary"]}
        last = {"candidate": "second", "findings": ["rounding"], "earlier_reviews": [old]}
        self.data = {"correction_history": [last], "review_corrections": 2, "verified_candidate": "last"}
        self.finding = {"origin": "introduced", "edits": ["test"], "text": "discount"}

    def test_archived_reviews_are_counted_and_reset_with_the_baseline(self):
        self.assertEqual(progress.requested_field(self.data, 2, has_tests=True), progress.RESOLVED)
        self.assertIsNone(progress.requested_field(self.data, 2, has_tests=False))
        self.assertIsNone(progress.requested_field(self.data, 3, has_tests=True))
        self.data["correction_history"][0].pop("earlier_reviews")
        self.assertIsNone(progress.requested_field(self.data, 2, has_tests=True))
        self.data.pop("correction_history")
        self.assertEqual(progress.corrections(self.data), 0)
        self.assertIsNone(progress.requested_field(self.data, 2, has_tests=True))

    def test_new_findings_must_be_unique_and_name_writable_tests(self):
        original = deepcopy(self.data)
        fresh = progress.fresh_regression
        self.assertTrue(fresh(self.data, self.task, [self.finding], updated=set()))
        self.assertFalse(fresh(self.data, self.task, [self.finding], updated={"test"}))
        for change in ({"text": "BOUNDARY"}, {"text": "Rounding"}, {"edits": ["code"]},
                       {"edits": ["outside"]}, {"origin": "unknown"}):
            with self.subTest(change=change):
                self.assertFalse(fresh(self.data, self.task, [{**self.finding, **change}], updated=set()))
        duplicate = dict(self.finding, text="DISCOUNT")
        self.assertFalse(fresh(self.data, self.task, [self.finding, duplicate], updated=set()))
        self.assertEqual(self.data, original)

    def test_extension_requires_known_distinct_candidates(self):
        for candidate in ("first", "second", None):
            with self.subTest(candidate=candidate):
                data = dict(self.data, verified_candidate=candidate)
                self.assertFalse(progress.fresh_regression(data, self.task, [self.finding], updated=set()))

    def test_legacy_offer_needs_the_limit_event_and_no_prior_extension(self):
        review = {"verdict": "CHANGES_REQUIRED"}
        self.data.update(stage="BLOCKED", resume_stage="FINAL_REVIEW", final_review=review)
        self.assertIsNone(progress.at_limit(self.data, 2))
        self.data["events"] = [{"note": "Correction limit reached"}]
        self.assertEqual(progress.at_limit(self.data, 2), dict(review=review, security=False, at_limit=True,
                                                               candidate="last"))
        self.data["correction_history"][-1]["progress_tests"] = {"test": None}
        self.assertEqual(progress.requested_field(self.data, 2, has_tests=True), progress.VERIFIED)
        self.assertIsNone(progress.at_limit(self.data, 2))

    def test_decisions_do_not_import_the_workflow_or_booking_code(self):
        code = (f"import sys; sys.path.insert(0, {str(SRC)!r}); import verrun.workflow_steps.review_progress; "
                "print(' '.join(sorted(m for m in sys.modules if m.startswith('verrun.'))))")
        loaded = subprocess.check_output([sys.executable, "-IB", "-c", code], text=True).split()
        self.assertEqual(set(loaded), {"verrun.workflow_steps.review_progress", "verrun.workflow_steps",
                                      "verrun.finding_routing"})
