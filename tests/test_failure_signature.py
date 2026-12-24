"""Keep the public workflow import for users of the correction signature."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import corrections, workflow


class FailureSignatureTest(unittest.TestCase):
    def test_workflow_exports_the_same_function(self):
        self.assertIs(workflow.failure_signature, corrections.failure_signature)
