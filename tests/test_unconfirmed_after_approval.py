"""What is left to read after an approval says that no test was linked to a requirement.

SUMMARY.md quotes the final review, and an automatic run ends without a person having read the approval. Both must say
whose words these are. The data is synthetic and written by the test. No model, network or provider CLI is used.
"""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main as app
from verrun import task_summary, views
from verrun.core import sha

REVIEW = "- AC1: met. The page holds at most 50 orders.\n"
UNLINKED = "Verrun does not link tests to individual requirements."  # the words of the Criteria row at the final approval


class UnconfirmedAfterApproval(unittest.TestCase):
    def quoted(self, review):
        info = {"path": "report.md", "sha256": sha(review.encode())}
        data = {"final_review": {"artifact": info},
                "approvals": {"final": {"binding": {"final_review": info["sha256"]}}}}
        return task_summary.excerpt(data, lambda _: review)

    def ending(self, **delivered):
        """The last text of an automatic run that delivered a commit, or the patch the owner asked for."""
        flow = SimpleNamespace(task={"id": "F001"}, data={"stage": "COMPLETED", **delivered})
        output = io.StringIO()
        with patch.object(app, "verified_delivery", return_value="0123456789abcdef"), \
                patch.object(views, "delivery_lookup", return_value={"state": "patch"}), \
                patch.object(app.commit, "patch_next_step", return_value=("Read the patch.", ["verrun diff F001"])), \
                redirect_stdout(output):
            self.assertEqual(app.auto_result(flow), 0)
        return " ".join(output.getvalue().split())

    def test_the_summary_says_whose_words_the_quoted_review_is_before_it_quotes_them(self):
        lines = self.quoted(REVIEW)
        label = "A model wrote this. " + UNLINKED
        self.assertIn(label, lines)
        self.assertLess(lines.index(label), next(at for at, line in enumerate(lines) if "AC1: met" in line))

    def test_no_label_stands_alone_when_there_is_no_review_to_quote(self):
        self.assertEqual(self.quoted(""), [])

    def test_an_automatic_run_ends_by_asking_the_owner_to_check_each_requirement(self):
        for name, delivered in {"commit": {}, "patch": {"patch_delivery": True}}.items():
            with self.subTest(delivered=name):
                self.assertIn("Check each requirement against the diff. " + UNLINKED, self.ending(**delivered))


if __name__ == "__main__":
    unittest.main()
