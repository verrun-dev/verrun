"""F055: the choices the refiner made for the person, at the final approval, in the report and in report --json.

The entries come from the Uncertainties section of the task's specification and are read each time they are shown.
Every specification here is synthetic and written by the test. No model, network or provider CLI is used: the task
runs with the fake providers and scripted checks of test_tests_before_implementation.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_tests_before_implementation as tests_first
from verrun import chosen, views
from verrun import main as app
from verrun.core import identity

MARK = "F055:"
LABEL = "Chosen for you"
HEADING = "## Chosen for you"
TWO = ["Fall back to world when no value is set.", "Keep the old name as an alias."]
TEN = [f"Choice number {number} was made for you." for number in range(1, 11)]
NONE_FORMS = ("None", "None.", "none", "-", "n/a", "N/A.", "No uncertainties", "No Uncertainties.", "- None.", "")
SECRET = "s" + "k-" + "Q7" * 12  # assembled at runtime; the redaction of shown text replaces it
FRAGMENT = SECRET[:7]
CONTROL = "Keep\x07 the bell"
SHOWN_CONTROL = "Keep? the bell"


def items(entries):
    return "".join(f"- {entry}\n" for entry in entries)


def spec(body, heading="## Uncertainties"):
    return f"# F055 · synthetic\n\n## Scope\n\nSynthetic scope.\n\n{heading}\n\n{body}"


def straddling():
    """An entry whose credential-like value starts at character 290, so a cut at 300 before redaction splits it."""
    return "w" * 289 + " " + SECRET + " tail"


def labels(text):
    """The labels of an approval summary in order: lines indented by exactly two spaces."""
    return [line[2:].split("  ")[0].strip() for line in str(text).splitlines()
            if line.startswith("  ") and not line.startswith("   ")]


class EntriesTest(unittest.TestCase):
    def test_two_list_items_are_two_entries_with_their_wording(self):
        self.assertEqual(chosen.entries(spec(items(TWO))), TWO, f"{MARK} one entry per list item, wording kept")

    def test_every_list_marker_starts_an_entry(self):
        body = "* Star item.\n+ Plus item.\n1. Numbered item.\n2. Second numbered item.\n"
        self.assertEqual(chosen.entries(spec(body)),
                         ["Star item.", "Plus item.", "Numbered item.", "Second numbered item."],
                         f"{MARK} -, *, + and 1. each start an entry")

    def test_a_continuation_line_joins_its_item_on_one_line(self):
        body = "1. The request does not say whether to round;\n   values are rounded down.\n2. Names stay as they are.\n"
        self.assertEqual(chosen.entries(spec(body)),
                         ["The request does not say whether to round; values are rounded down.",
                          "Names stay as they are."], f"{MARK} a continuation line is part of its item, on one line")

    def test_an_intro_line_before_the_list_is_not_an_entry(self):
        body = "The refiner assumed the following.\n\n" + items(TWO)
        self.assertEqual(chosen.entries(spec(body)), TWO, f"{MARK} text before the first item is dropped")

    def test_an_indented_sub_item_is_its_own_entry(self):
        body = "- Outer choice.\n  - Inner choice.\n"
        self.assertEqual(chosen.entries(spec(body)), ["Outer choice.", "Inner choice."],
                         f"{MARK} a sub-item is an entry of its own")

    def test_a_paragraph_without_a_list_is_one_entry(self):
        text = "The request does not say whether to round; values are rounded down."
        self.assertEqual(chosen.entries(spec(text + "\n")), [text], f"{MARK} one paragraph is one entry")
        body = "First paragraph\nstill the first.\n\nSecond paragraph.\n"
        self.assertEqual(chosen.entries(spec(body)), ["First paragraph still the first.", "Second paragraph."],
                         f"{MARK} paragraphs are separated by blank lines and each is one line")

    def test_a_section_that_says_none_gives_no_entries(self):
        for form in NONE_FORMS:
            with self.subTest(form=form):
                self.assertEqual(chosen.entries(spec(form + "\n")), [], f"{MARK} {form!r} says there are none")

    def test_a_missing_section_gives_no_entries(self):
        self.assertEqual(chosen.entries("# F055\n\n## Scope\n\nSynthetic scope.\n"), [],
                         f"{MARK} no Uncertainties heading, no entries")
        self.assertEqual(chosen.entries(""), [], f"{MARK} an empty specification has no entries")

    def test_text_that_starts_with_a_none_word_but_says_more_is_an_entry(self):
        for text in ("None of the above are settled.", "No uncertainties about naming, but rounding is assumed."):
            with self.subTest(text=text):
                self.assertEqual(chosen.entries(spec(text + "\n")), [text], f"{MARK} a real entry, not none")
                self.assertEqual(chosen.entries(spec(f"- {text}\n")), [text], f"{MARK} also as a list item")

    def test_the_next_heading_ends_the_section(self):
        text = spec(items(TWO)) + "\n## Notes\n\n- Not a choice.\n"
        self.assertEqual(chosen.entries(text), TWO, f"{MARK} a later '## ' heading ends the section")

    def test_a_heading_with_a_note_is_the_section(self):
        self.assertEqual(chosen.entries(spec(items(TWO), "## Uncertainties (assumed)")), TWO,
                         f"{MARK} the heading rules of scope_mentions.heading_name apply")

    def test_the_reader_returns_every_entry(self):
        self.assertEqual(chosen.entries(spec(items(TEN))), TEN, f"{MARK} the reader itself does not cap the list")


class ShownEntriesTest(unittest.TestCase):
    def flow(self, text):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "SPEC.md"
        if text is not None:
            path.write_text(text, encoding="utf-8")
        return SimpleNamespace(spec_path=path, task={"id": "F055"})

    def test_two_entries_are_shown_as_written(self):
        self.assertEqual(views.chosen_for_you(self.flow(spec(items(TWO)))), TWO, f"{MARK} both entries are shown")

    def test_ten_entries_show_eight_and_a_line_with_the_rest(self):
        flow = self.flow(spec(items(TEN)))
        shown = views.chosen_for_you(flow)
        self.assertEqual(len(shown), 9, f"{MARK} eight entries and one line more")
        self.assertEqual(shown[:8], TEN[:8], f"{MARK} the first eight entries, in order")
        self.assertIn("2 more", shown[-1], f"{MARK} the last line names how many are left out")
        self.assertTrue(shown[-1].endswith(views.command(flow, "show")), f"{MARK} and the show command: {shown[-1]}")

    def test_exactly_eight_entries_have_no_line_more(self):
        self.assertEqual(views.chosen_for_you(self.flow(spec(items(TEN[:8])))), TEN[:8],
                         f"{MARK} at the limit nothing is left out")

    def test_nine_entries_show_eight_and_one_more(self):
        flow = self.flow(spec(items(TEN[:9])))
        shown = views.chosen_for_you(flow)
        self.assertEqual(shown[:8], TEN[:8], f"{MARK} eight entries are shown")
        self.assertEqual(len(shown), 9, f"{MARK} plus one line")
        self.assertIn("1 more", shown[-1], f"{MARK} one is left out")
        self.assertTrue(shown[-1].endswith(views.command(flow, "show")), f"{MARK} the show command: {shown[-1]}")

    def test_a_long_entry_is_cut_to_300_characters(self):
        self.assertEqual(views.chosen_for_you(self.flow(spec(items(["x" * 400])))), ["x" * 300],
                         f"{MARK} an entry is cut to 300 characters")

    def test_redaction_comes_before_the_cut(self):
        shown = views.chosen_for_you(self.flow(spec(items([straddling()]))))
        self.assertEqual(len(shown), 1, f"{MARK} one entry")
        self.assertLessEqual(len(shown[0]), 300, f"{MARK} the entry is at most 300 characters")
        self.assertIn("[redacted]", shown[0], f"{MARK} the credential-like value is redacted")
        self.assertNotIn(SECRET, shown[0], f"{MARK} the value is not shown")
        self.assertNotIn(FRAGMENT, shown[0], f"{MARK} no part of the value is left by the cut")

    def test_a_control_character_is_shown_as_a_question_mark(self):
        self.assertEqual(views.chosen_for_you(self.flow(spec(items([CONTROL])))), [SHOWN_CONTROL],
                         f"{MARK} entries are made printable")

    def test_none_or_no_specification_shows_nothing(self):
        self.assertEqual(views.chosen_for_you(self.flow(spec("None.\n"))), [], f"{MARK} None. shows nothing")
        self.assertEqual(views.chosen_for_you(self.flow(None)), [], f"{MARK} a missing specification shows nothing")


class ShownFixture(tests_first.Fixture):
    def final(self):
        """A task at its final approval, with the binding the final approval asks for."""
        flow = self.start()
        bindings = []
        with redirect_stdout(StringIO()):
            flow.approve("final", lambda kind, binding: bindings.append(binding) or False)
        self.assertTrue(bindings, "fixture: the final approval is asked for")
        self.original = flow.spec_path.read_text(encoding="utf-8")
        self.assertIn("## Uncertainties", self.original, "fixture: the specification has the section")
        return flow, bindings[-1]

    def uncertain(self, flow, body):
        """The task's specification with only its Uncertainties section replaced."""
        head, _, rest = self.original.partition("## Uncertainties")
        parts = rest.split("\n## ", 1)
        tail = "\n## " + parts[1] if len(parts) > 1 else ""
        flow.spec_path.write_text(head + "## Uncertainties\n\n" + body + tail, encoding="utf-8")

    def summary(self, flow, binding):
        text = views.approval_summary(flow, "final", binding)
        self.assertIsNotNone(text, "fixture: the final approval can be explained")
        return str(text)

    def report(self, flow):
        return views.report_markdown(flow, views.status(flow))

    def report_json(self, flow):
        out = StringIO()
        with redirect_stdout(out):
            code = app.report(flow, None, SimpleNamespace(json=True, verbose=False))
        self.assertEqual(code, 0, "fixture: report --json works")
        return json.loads(out.getvalue())

    def section(self, lines):
        """The non-blank lines between the Chosen for you heading and the Model calls heading."""
        start, calls = lines.index(HEADING), lines.index("## Model calls")
        self.assertLess(start, calls, f"{MARK} the section comes before Model calls")
        return [line for line in lines[start + 1:calls] if line.strip()]


class FinalApprovalTest(ShownFixture):
    def test_chosen_for_you_follows_you_approve_with_both_entries(self):
        flow, binding = self.final()
        self.uncertain(flow, items(TWO))
        text = self.summary(flow, binding)
        found = labels(text)
        self.assertIn(LABEL, found, f"{MARK} the final approval has a part Chosen for you")
        self.assertEqual(found.count(LABEL), 1, f"{MARK} exactly one such part")
        self.assertEqual(found.index(LABEL), found.index("You approve") + 1, f"{MARK} right after You approve: {found}")
        self.assertLess(found.index(LABEL), found.index("Kept"), f"{MARK} and before Kept")
        lines = text.splitlines()
        start = next(index for index, line in enumerate(lines) if line.startswith(f"  {LABEL}"))
        end = next(index for index, line in enumerate(lines) if line.startswith("  Kept"))
        part = "\n".join(lines[start:end])
        for entry in TWO:
            self.assertIn(entry, part, f"{MARK} the entry is in the Chosen for you part")

    def test_nothing_is_shown_when_there_are_no_entries(self):
        flow, binding = self.final()
        for body in ("None.\n", "No uncertainties\n"):
            with self.subTest(body=body):
                self.uncertain(flow, body)
                self.assertNotIn(LABEL, self.summary(flow, binding), f"{MARK} no part when the section says none")
        flow.spec_path.unlink()
        self.assertNotIn(LABEL, self.summary(flow, binding), f"{MARK} no part without a specification")

    def test_entries_are_redacted_and_printable(self):
        flow, binding = self.final()
        self.uncertain(flow, items([straddling(), CONTROL]))
        text = self.summary(flow, binding)
        self.assertIn("[redacted]", text, f"{MARK} the credential-like value is redacted")
        self.assertNotIn(SECRET, text, f"{MARK} the raw value is not in the summary")
        self.assertNotIn(FRAGMENT, text, f"{MARK} no part of the value is in the summary")
        self.assertIn(SHOWN_CONTROL, text, f"{MARK} a control character is shown as ?")
        self.assertNotIn("\x07", text, f"{MARK} the control character itself is not shown")

    def test_scope_plan_and_new_baseline_summaries_do_not_change(self):
        flow, _ = self.final()
        approvals = flow.data["approvals"]

        def others():
            current = identity(flow.root, flow.cfg)
            renewed = {"source_fingerprint": current["fingerprint"], "baseline_commit": current["commit"],
                       "policy_hash": flow.data.get("policy_hash"), "task_hash": flow.data.get("task_hash")}
            return {"baseline": views.approval_summary(flow, "baseline", approvals["baseline"]["binding"]),
                    "plan": views.approval_summary(flow, "plan", approvals["plan"]["binding"]),
                    "new source baseline": views.approval_summary(flow, "new source baseline", renewed)}

        before = others()
        self.uncertain(flow, items(TWO))
        after = others()
        for kind, text in after.items():
            with self.subTest(kind=kind):
                self.assertIsNotNone(text, "fixture: the summary can be made")
                self.assertNotIn(LABEL, text, f"{MARK} the {kind} summary has no Chosen for you")
                self.assertEqual(text, before[kind], f"{MARK} the {kind} summary does not change")


class ReportTest(ShownFixture):
    def test_the_section_sits_right_before_model_calls_with_both_entries(self):
        flow, _ = self.final()
        self.uncertain(flow, items(TWO))
        self.assertEqual(views.chosen_for_you(flow), TWO, f"{MARK} both entries are read from the specification")
        lines = self.report(flow).splitlines()
        self.assertEqual(lines.count(HEADING), 1, f"{MARK} the report has one Chosen for you section")
        self.assertEqual(self.section(lines), [f"- {views.learning_text(entry)}" for entry in TWO],
                         f"{MARK} only the entries, as inert Markdown, directly before Model calls")

    def test_the_section_follows_the_learning_candidates(self):
        flow, _ = self.final()
        self.uncertain(flow, items(TWO))
        flow.data["learning_candidates"] = [{"status": "pending", "title": "Synthetic title", "rule": "Synthetic rule"}]
        lines = self.report(flow).splitlines()
        learning = lines.index("## Learning candidates (pending)")
        self.assertLess(learning, lines.index(HEADING), f"{MARK} Chosen for you comes after Learning candidates")
        self.assertEqual(self.section(lines), [f"- {views.learning_text(entry)}" for entry in TWO],
                         f"{MARK} and still directly before Model calls")

    def test_ten_entries_show_eight_and_the_line_with_the_rest(self):
        flow, _ = self.final()
        self.uncertain(flow, items(TEN))
        shown = views.chosen_for_you(flow)
        self.assertEqual(len(shown), 9, f"{MARK} eight entries and one line more")
        self.assertTrue(shown[-1].endswith(views.command(flow, "show")), f"{MARK} the show command: {shown[-1]}")
        self.assertEqual(self.section(self.report(flow).splitlines()),
                         [f"- {views.learning_text(entry)}" for entry in shown],
                         f"{MARK} the report shows the same list, the overflow line included")

    def test_entries_stay_inert_markdown(self):
        flow, _ = self.final()
        entries = ["Use `code`, [link](x) and a|b.", "# Not a heading."]
        self.uncertain(flow, items(entries))
        text = self.report(flow)
        self.assertEqual(self.section(text.splitlines()), [f"- {views.learning_text(entry)}" for entry in entries],
                         f"{MARK} entries are escaped as other shown text is")
        self.assertIn("\\`code\\`", text, f"{MARK} backticks are escaped")
        self.assertIn("\\#", text, f"{MARK} a leading # is escaped")
        self.assertIn("a\\|b", text, f"{MARK} a pipe is escaped")
        self.assertNotIn("[link](x)", text, f"{MARK} a link is not rendered")
        self.assertNotIn("- # Not a heading.", text, f"{MARK} a heading is not rendered")

    def test_no_section_without_entries(self):
        flow, _ = self.final()
        self.uncertain(flow, "None.\n")
        self.assertNotIn(HEADING, self.report(flow), f"{MARK} no section when the section says none")
        flow.spec_path.unlink()
        self.assertNotIn(HEADING, self.report(flow), f"{MARK} no section without a specification")

    def test_entries_are_redacted_and_printable(self):
        flow, _ = self.final()
        self.uncertain(flow, items([straddling(), CONTROL]))
        text = self.report(flow)
        self.assertIn(HEADING, text, f"{MARK} the section is shown")
        for raw in (SECRET, FRAGMENT, views.learning_text(FRAGMENT)):
            self.assertNotIn(raw, text, f"{MARK} no part of the credential-like value is in the report")
        self.assertNotIn("\x07", text, f"{MARK} the control character itself is not in the report")
        self.assertIn(f"- {views.learning_text(SHOWN_CONTROL)}", text.splitlines(), f"{MARK} it is shown as ?")

    def test_status_data_has_no_report_section(self):
        flow, _ = self.final()
        self.uncertain(flow, items(TWO))
        self.assertNotIn(HEADING, json.dumps(views.status(flow), ensure_ascii=False),
                         f"{MARK} the status data holds no report section")


class ReportJsonTest(ShownFixture):
    def test_the_json_lists_both_entries(self):
        flow, _ = self.final()
        self.uncertain(flow, items(TWO))
        document = self.report_json(flow)
        self.assertIn("chosen_for_you", document, f"{MARK} report --json has the key")
        self.assertEqual(document["chosen_for_you"], TWO, f"{MARK} the two entries")
        self.assertEqual(document["chosen_for_you"], views.chosen_for_you(flow), f"{MARK} the same list as the views")

    def test_the_json_list_is_empty_without_entries(self):
        flow, _ = self.final()
        self.uncertain(flow, "None.\n")
        self.assertEqual(self.report_json(flow)["chosen_for_you"], [], f"{MARK} None. gives an empty list")
        flow.spec_path.unlink()
        self.assertEqual(self.report_json(flow)["chosen_for_you"], [], f"{MARK} no specification gives an empty list")

    def test_ten_entries_give_eight_and_the_line_with_the_rest(self):
        flow, _ = self.final()
        self.uncertain(flow, items(TEN))
        found = self.report_json(flow)["chosen_for_you"]
        self.assertEqual(len(found), 9, f"{MARK} eight entries and one line more")
        self.assertEqual(found[:8], TEN[:8], f"{MARK} the first eight entries")
        self.assertIn("2 more", found[-1], f"{MARK} the last line names how many are left out")
        self.assertTrue(found[-1].endswith(views.command(flow, "show")), f"{MARK} and the show command: {found[-1]}")

    def test_entries_are_redacted_and_printable(self):
        flow, _ = self.final()
        self.uncertain(flow, items([straddling(), CONTROL]))
        document = self.report_json(flow)
        found = document["chosen_for_you"]
        self.assertEqual(len(found), 2, f"{MARK} both entries are listed")
        self.assertIn("[redacted]", found[0], f"{MARK} the credential-like value is redacted")
        self.assertLessEqual(len(found[0]), 300, f"{MARK} the entry is at most 300 characters")
        self.assertEqual(found[1], SHOWN_CONTROL, f"{MARK} a control character is shown as ?")
        whole = json.dumps(document, ensure_ascii=False)
        for raw in (SECRET, FRAGMENT, "\x07"):
            self.assertNotIn(raw, whole, f"{MARK} the raw text is nowhere in the JSON")


if __name__ == "__main__":
    unittest.main()
