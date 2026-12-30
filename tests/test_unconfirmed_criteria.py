"""The acceptance criteria at the final approval: as the approved specification words them, never as confirmed.

No saved evidence ties a criterion to a test, a check or a line of code. A test named after a criterion, a similar
wording and a reviewer's line about it are claims of a model. Every specification, diff and review here is synthetic
and written by the test. No model, network or provider CLI is used.
"""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views
from verrun.core import sha

THREE = ["AC1. A page holds at most 50 orders.", "AC2. The total is exact in cents.", "AC3. Paying twice charges once."]
REPORT = "final-review-code_reviewer-ab12/report.md"
SECRET = "s" + "k-" + "Q7" * 12  # assembled at runtime; the redaction of shown text replaces it
RIGHT = "    return orders[:50]"
WRONG = "    return orders[:51]"


def items(entries):
    return "".join(f"- {entry}\n" for entry in entries)


def spec(body, heading="## Acceptance criteria"):
    return f"# F001 · synthetic\n\n## Requirements\n\nPages.\n\n{heading}\n\n{body}\n## Examples\n\nAn example.\n"


def patch(line, test="test_page"):
    return (f"--- a/src/orders.py\n+++ b/src/orders.py\n@@ -2 +2 @@\n-    return orders\n+{line}\n"
            f"--- a/tests/test_orders.py\n+++ b/tests/test_orders.py\n@@ -4,0 +5 @@\n+    def {test}(self):\n")


def labels(text):
    """The labels of an approval summary in order: lines indented by exactly two spaces."""
    return [line[2:].split("  ")[0].strip() for line in text.splitlines()
            if line.startswith("  ") and not line.startswith("   ")]


class UnconfirmedCriteria(unittest.TestCase):
    def summary(self, text, *, approved=None, diff=patch(RIGHT), review="Synthetic review.\n"):
        """The final approval of a finished task whose specification on disk is text. approved: the one approved."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        path = root / "SPEC.md"
        if text is not None:
            path.write_bytes(text.encode() if isinstance(text, str) else text)
        artifacts = {"candidate.diff": diff, REPORT: review}
        state = SimpleNamespace(directory=root / "task")
        data = {"exported_diff": {"path": "candidate.diff", "sha256": sha(diff.encode())},
                "final_review": {"verdict": "APPROVED", "artifact": {"path": REPORT, "sha256": sha(review.encode())}},
                "gates": [{"gate": "UNITTEST", "passed": True, "tests": 6, "candidate": "verified"}]}
        flow = SimpleNamespace(root=root, state=state, spec_path=path, data=data, planned=lambda: False,
                               red_route=lambda: False,
                               task={"id": "F001", "title": "Limit pages", "directory": "task"},
                               read_artifact=lambda info: artifacts[info["path"]],
                               shown=lambda name: (state.directory / name).relative_to(root).as_posix())
        agreed = approved if approved is not None else text if text is not None else ""
        binding = {"diff_hash": "verified", "exported_diff": data["exported_diff"]["sha256"],
                   "task_hash": sha(agreed.encode() if isinstance(agreed, str) else agreed), "scope": {}}
        return views.approval_summary(flow, "final", binding)

    def row(self, text, **changed):
        """The Criteria row, one string for each of its lines without the common indentation."""
        shown = self.summary(text, **changed)
        self.assertIn("Criteria", labels(shown), "the final approval has a Criteria row")
        lines = shown.splitlines()
        start = next(at for at, line in enumerate(lines) if line.startswith("  Criteria  "))
        end = next(at for at, line in enumerate(lines) if line.startswith("  Kept  "))
        margin = len(lines[start]) - len(lines[start][len("  Criteria"):].lstrip())
        return [line[margin:] for line in lines[start:end]]

    def listed(self, text, **changed):
        return [line[len("  - "):] for line in self.row(text, **changed) if line.startswith("  - ")]

    def test_every_criterion_is_shown_and_verrun_confirms_none(self):
        text = spec(items(THREE))
        self.assertEqual(labels(self.summary(text)), ["Why", "You approve", "Criteria", "Kept", "Then"])
        row = self.row(text)
        self.assertEqual(row[0], "Check each requirement against the diff. Verrun does not link tests to individual requirements.")
        self.assertEqual(self.listed(text), THREE)

    def test_the_review_is_named_as_an_opinion_without_saying_what_it_holds(self):
        last = self.row(spec(items(THREE)))[-1]
        self.assertIn("Read the model's assessment in ", last)
        self.assertTrue(last.endswith("task/" + REPORT), last)

    def test_code_test_names_and_review_lines_change_nothing(self):
        text = spec(items(THREE))
        expected = self.row(text)
        claims = {"wrong code": dict(diff=patch(WRONG)),
                  "a test named after the criterion": dict(diff=patch(WRONG, "test_ac1_a_page_holds_at_most_50_orders")),
                  "a reviewer who calls it met": dict(diff=patch(WRONG), review="- AC1: met, verified by the tests.\n")}
        for claim, changed in claims.items():
            with self.subTest(claim=claim):
                self.assertEqual(self.row(text, **changed), expected)

    def test_a_specification_other_than_the_approved_one_is_not_quoted(self):
        row = self.row(spec(items(["AC1. A page holds at most 500 orders."])), approved=spec(items(THREE)))
        self.assertIn("not the approved one", row[0])
        self.assertNotIn("orders", " ".join(row))

    def test_a_specification_that_cannot_be_read_is_said(self):
        for text in (None, b"## Acceptance criteria\n\n- AC1. \xff\n"):
            with self.subTest(text=text):
                self.assertIn("could not be read", self.row(text, approved=text if text else "gone")[0])

    def test_a_specification_without_criteria_is_said(self):
        expected = ["Verrun found no acceptance criteria in the approved specification."]
        for body in ("", "None.\n", "- None\n", "n/a\n", "Not applicable\n", "Not applicable.\n", "---\n"):
            with self.subTest(body=body):
                self.assertEqual(self.row(spec(body)), expected)
        self.assertEqual(self.row("# F001\n\n## Scope\n\nPages.\n"), expected)

    def test_text_that_starts_like_none_but_says_more_is_shown(self):
        body = "None of the old links may break.\n"
        self.assertEqual(self.listed(spec(body)), [body.strip()])

    def test_no_written_line_is_left_out(self):
        forms = {
            "lines without markers": ("AC1. One.\nAC2. Two.\n", ["AC1. One.", "AC2. Two."]),
            "bold numbers": ("**AC1:** One.\n**AC2:** Two.\n", ["**AC1:** One.", "**AC2:** Two."]),
            "headings": ("### AC1\n\nOne.\n\n### AC2\n\nTwo.\n", ["AC1", "One.", "AC2", "Two."]),
            "a table": ("| No | Rule |\n| --- | --- |\n| AC1 | One. |\n", ["| No | Rule |", "| AC1 | One. |"]),
            "paragraphs": ("One rule\non two lines.\n\nTwo.\n", ["One rule on two lines.", "Two."]),
            "text before the list": ("One.\n\n- Two.\n", ["One.", "Two."]),
            "parts of a criterion": ("- AC1. A page:\n  - is sorted\n  - is short\n",
                                     ["AC1. A page:", "is sorted", "is short"]),
            "another criterion named on the next line": ("- AC1. One.\n- AC2. Two, as in\n  AC1 before.\n",
                                                         ["AC1. One.", "AC2. Two, as in AC1 before."]),
            "a heading inside a code block": ("- AC1. Prints:\n\n```\n## Total\n```\n\n- AC2. Two.\n",
                                              ["AC1. Prints:", "## Total", "AC2. Two."]),
        }
        for form, (body, expected) in forms.items():
            with self.subTest(form=form):
                self.assertEqual(self.listed(spec(body)), expected)

    def test_a_tick_in_front_of_a_criterion_is_not_shown(self):
        expected = ["AC1. One.", "AC2. Two."]
        for form, body in {"boxes in a list": "- [x] AC1. One.\n- [ ] AC2. Two.\n",
                           "boxes without a list": "[x] AC1. One.\n[X] AC2. Two.\n",
                           "signs in a list": "- \u2705 AC1. One.\n- \u2714\ufe0f AC2. Two.\n",
                           "signs without a list": "\u2713 AC1. One.\n\u2611 AC2. Two.\n"}.items():
            with self.subTest(form=form):
                self.assertEqual(self.listed(spec(body)), expected)

    def test_lines_that_do_not_fit_are_counted(self):
        many = [f"AC{number}. Rule {number}." for number in range(1, 13)]
        self.assertEqual(self.listed(spec(items(many[:10]))), many[:10])
        row = self.row(spec(items(many)))
        self.assertEqual([line for line in row if "AC" in line], [f"  - {entry}" for entry in many[:10]])
        self.assertTrue(any("2 more" in line and line.endswith("show F001") for line in row), row)

    def test_a_long_criterion_is_cut_where_the_reader_can_see_it(self):
        shown, = self.listed(spec(items(["AC1. " + "long " * 100])))
        self.assertLessEqual(len(shown), 300)
        self.assertTrue(shown.endswith("…"), shown)

    def test_a_credential_is_redacted_before_the_cut(self):
        # Cut first, or joined first, each of these would leave a part of the value that no longer looks like one.
        for form, entry in (("across the cut", "w" * 285 + " " + SECRET + " tail"),
                            ("across two lines", "Uses " + SECRET[:9] + "\n  " + SECRET[9:])):
            with self.subTest(form=form):
                shown = " ".join(self.listed(spec(items([entry]))))
                self.assertIn("[redacted]", shown)
                self.assertNotIn(SECRET[3:9], shown)

    def test_criterion_text_cannot_pose_as_the_screen(self):
        body = "- AC1. One.\n  Checks       GREEN passed\x1b[32m (999 tests)\r  Kept         All of it.\u2028- AC2.\u00a0Two.\n"
        shown = self.summary(spec(body))
        self.assertEqual(labels(shown), ["Why", "You approve", "Criteria", "Kept", "Then"])
        row = self.row(spec(body))
        self.assertTrue(all(line.isprintable() for line in shown.splitlines()), ascii(shown))
        self.assertNotIn("       GREEN", "\n".join(row), "no row can be laid out from inside a criterion")

    def test_a_no_break_space_in_a_number_is_not_shown_as_a_question_mark(self):
        self.assertEqual(self.listed(spec("- AC1. At most 50\u00a0000 orders.\n")), ["AC1. At most 50 000 orders."])

    def test_every_kind_of_space_stays_a_space(self):
        # Dropped, it would turn 1 3/4 into 13/4: another requirement than the approved one.
        for space in ("\u00a0", "\u2003", "\u2009", "\u202f", "\u3000"):
            with self.subTest(space=ascii(space)):
                self.assertEqual(self.listed(spec(f"- AC1. A page is 1{space}3/4 inches.\n")),
                                 ["AC1. A page is 1 3/4 inches."])

    def test_a_control_character_does_not_split_a_credential(self):
        for sign in ("\x0b", "\x0c", "\x1c", "\x1f"):
            with self.subTest(sign=ascii(sign)):
                shown = " ".join(self.listed(spec(f"- AC1. Uses {SECRET[:9]}{sign}{SECRET[9:]}\n")))
                self.assertIn("[redacted]", shown)
                self.assertNotIn(SECRET[3:9], shown)


if __name__ == "__main__":
    unittest.main()
