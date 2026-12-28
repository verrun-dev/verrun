"""Retry advice is a decision on ordinary values, independent of model calls or a running project."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked
from verrun.intake import MissingTitle
from verrun.workflow_steps.red_feedback import feedback
from verrun.workflow_steps.refinement_retry import EMPTY_IMPLEMENTATION, refusal


class RetryAdviceTest(unittest.TestCase):
    def test_only_the_typed_missing_title_is_retried_automatically(self):
        error = MissingTitle("a title is required")
        self.assertIsNone(refusal(error, automatic=False))
        self.assertIsNone(refusal(Blocked(str(error)), automatic=True))
        self.assertTrue(refusal(error, automatic=True).keep_draft)
        scope = refusal(Blocked(EMPTY_IMPLEMENTATION), automatic=True)
        self.assertFalse(scope.keep_draft)
        self.assertIn("needs_clarification", scope.advice())

    def test_zero_tests_and_a_gap_that_does_not_reproduce_have_different_limits(self):
        record = dict(exit_code=0, tests=0, errors=0, failures=0)
        note, limit = feedback(record, {}, {})
        self.assertIsNone(limit)
        self.assertIn("Check compilation and test discovery", note)
        note, limit = feedback(dict(record, tests=1), {}, {})
        self.assertEqual(limit, 1)
        self.assertIn("Every test passed", note)
        self.assertIsNone(feedback(dict(record, tests=True), {}, {})[1])
        note, limit = feedback(dict(record, tests=2, skipped=1), {}, {})
        self.assertIsNone(limit)
        self.assertNotIn("Every test passed", note)
        self.assertIn("No test may be skipped", note)
