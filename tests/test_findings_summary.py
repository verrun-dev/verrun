"""The workflow's public name survives moving the review summary."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import finding_routing, workflow


class FindingsSummaryTest(unittest.TestCase):
    def test_workflow_exports_the_same_function(self):
        self.assertIs(workflow.findings_summary, finding_routing.findings_summary)
