"""F043: files the specification names outside its approved scope are shown at the scope approval.

The sections Scope, Requirements and Acceptance criteria of a refined specification may name a workspace file
that is neither a test file nor an implementation file of the scope. The scope approval names it, and an
automatic run stops there for a person, before the first writing model call. Detection makes no model call.
The real CLI runs here with fake agents and fake build checks, on synthetic files only.
"""
import unittest

import test_auto_run as auto
import test_verrun as legacy
from verrun import main as app
from verrun import scope_mentions, views
from verrun.intake import HEADINGS

MARK = "[F043 regression]"
REASON = "named by the specification but not in the scope"
FILLER = "Relevant evidence or explicit scope."
PROPERTIES = "shop-dsl/src/main/resources/application.properties"
SHARED = ("shop-dsl/src/main/resources/settings.yml", "shop-functions/src/main/resources/settings.yml")

CONFIG = "src/app/Config.java"
PROPS = "src/main/resources/application.properties"
FILES = [CONFIG, PROPS, "a/settings.yml", "b/settings.yml", "docs/guide.md", "verrun"]


def specification(sections, key="F001"):
    """A refined specification with every required section; sections maps a heading to its text."""
    return f"# {key} · canonical\n\n" + "\n".join(
        f"## {heading}\n\n{sections.get(heading, FILLER)}\n" for heading in HEADINGS)


class SectionTest(unittest.TestCase):
    def test_the_reported_sections_are_the_three_the_specification_names(self):
        self.assertEqual(set(scope_mentions.REPORTED), {"Scope", "Requirements", "Acceptance criteria"}, MARK)
        self.assertTrue(set(scope_mentions.REPORTED) <= set(HEADINGS), MARK)

    def test_only_scope_requirements_and_acceptance_criteria_are_read(self):
        text = scope_mentions.section_text(specification({
            "Scope": "alpha words", "Requirements": "beta words", "Acceptance criteria": "gamma words",
            "Out of scope": "delta words", "Current behavior": "epsilon words", "Dependencies": "zeta words"}))
        for kept in ("alpha", "beta", "gamma"):
            self.assertIn(kept, text, f"{MARK} {kept}")
        for dropped in ("delta", "epsilon", "zeta"):
            self.assertNotIn(dropped, text, f"{MARK} {dropped}")

    def test_a_heading_with_a_note_in_brackets_is_still_its_section(self):
        spec = specification({"Requirements": "beta words"}).replace("## Requirements\n", "## Requirements (numbered)\n")
        self.assertIn("beta", scope_mentions.section_text(spec), MARK)


class NamedOutsideTest(unittest.TestCase):
    def outside(self, sections, scope=(CONFIG,)):
        return list(scope_mentions.named_outside(specification(sections), FILES, list(scope)))

    def test_a_full_path_under_scope_outside_the_scope_is_reported(self):
        self.assertEqual(self.outside({"Scope": f"Change {CONFIG} and {PROPS}"}), [PROPS], MARK)

    def test_a_full_path_under_requirements_or_acceptance_criteria_is_reported(self):
        for heading in ("Requirements", "Acceptance criteria"):
            with self.subTest(heading=heading):
                self.assertEqual(self.outside({heading: f"1. Read the port from {PROPS} at start."}), [PROPS],
                                 f"{MARK} {heading}")

    def test_a_full_path_inside_quotes_or_followed_by_punctuation_is_reported(self):
        for text in (f"Change `{PROPS}`, then rebuild.", f"Change {PROPS}.", f"Change ({PROPS}).",
                     f'Change "{PROPS}"; nothing else.', f"Change ./{PROPS} too.", f"Files: [{PROPS}]"):
            with self.subTest(text=text):
                self.assertEqual(self.outside({"Scope": text}), [PROPS], f"{MARK} {text}")

    def test_a_bare_name_that_one_file_has_is_reported_as_its_path(self):
        self.assertEqual(self.outside({"Requirements": "Set the port in application.properties."}), [PROPS], MARK)

    def test_a_bare_name_that_two_files_share_is_not_reported(self):
        self.assertEqual(self.outside({"Requirements": "Keep `settings.yml` as it is."}), [], MARK)

    def test_the_full_path_of_a_file_whose_name_is_shared_is_reported(self):
        self.assertEqual(self.outside({"Scope": "Change a/settings.yml."}), ["a/settings.yml"], MARK)

    def test_names_in_other_sections_are_not_reported(self):
        for heading in HEADINGS:
            if heading in ("Scope", "Requirements", "Acceptance criteria"):
                continue
            with self.subTest(heading=heading):
                self.assertEqual(self.outside({heading: f"Mentions {PROPS} and application.properties."}), [],
                                 f"{MARK} {heading}")

    def test_files_in_the_scope_are_not_reported(self):
        sections = {"Scope": f"Change {CONFIG} and {PROPS}.", "Requirements": "Config.java reads the port."}
        self.assertEqual(self.outside(sections, scope=(CONFIG, PROPS)), [], MARK)

    def test_a_path_that_is_not_a_workspace_file_is_not_reported(self):
        self.assertEqual(self.outside({"Scope": "Change src/app/Missing.java and Missing.java."}), [], MARK)

    def test_an_ordinary_word_that_is_the_name_of_a_file_without_an_extension_is_not_reported(self):
        self.assertEqual(self.outside({"Requirements": "Run verrun again after the change."}), [], MARK)

    def test_a_file_named_several_times_is_reported_once(self):
        sections = {"Scope": f"Change {PROPS} and {PROPS}.", "Requirements": "application.properties keeps the port.",
                    "Acceptance criteria": f"`{PROPS}` holds the port."}
        self.assertEqual(self.outside(sections), [PROPS], MARK)


class ShownTest(unittest.TestCase):
    def test_a_path_is_made_printable_and_shortened(self):
        self.assertEqual(scope_mentions.shown("a\x1bb.txt"), "a?b.txt", MARK)
        long = scope_mentions.shown("d/" * 300 + "x.txt")
        self.assertLessEqual(len(long), 210, MARK)
        self.assertTrue(long.isprintable(), MARK)

    def test_the_answer_says_whether_a_task_may_change_the_file_under_classification(self):
        production = scope_mentions.writable_answer(legacy.CFG, "shop-dsl/src/main/kotlin/Other.kt")
        self.assertIn("a task may change it under [classification]", production, MARK)
        self.assertIn("production", production, MARK)
        test = scope_mentions.writable_answer(legacy.CFG, "shop-dsl/src/test/kotlin/Other.kt")
        self.assertIn("a task may change it under [classification]", test, MARK)
        self.assertIn("test", test, MARK)
        self.assertIn("no task may change it under [classification]",
                      scope_mentions.writable_answer(legacy.CFG, PROPERTIES), MARK)


class ScopeMentionRun(auto.AutoRun):
    """A Fast task of low risk whose refined specification is the text a test gives it."""

    def setUp(self):
        super().setUp()
        self.sections = {}
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "refine" and self.sections:
                result.data["report"] = specification(self.sections, result.data["task_id"])
            return result

        self.providers.invoke = invoke

    def add(self, *paths):
        """Synthetic resource files, committed like the rest of the owner's source."""
        for path in paths:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text("port = 8080\n")
        self.git("add", "--", *paths)
        self.git("commit", "-qm", "synthetic resources")

    def stopped_for_the_file(self, path):
        code, output = self.auto(*auto.NEW)
        data = self.flow().data
        self.assertEqual((code, data["stage"], data["approvals"]), (app.STOPPED, "REFINED", {}), f"{MARK} {output}")
        self.assertEqual(self.stages(), ["refine"], f"{MARK} no writing model call was made")
        self.assertIn(path, output, f"{MARK} {output}")
        self.assertIn(REASON, output, f"{MARK} {output}")
        self.assertFalse(self.committed(), MARK)
        return output

    def not_stopped_for_it(self):
        code, output = self.auto(*auto.NEW)
        self.assertNotIn(REASON, output, f"{MARK} {output}")
        self.assertIn("tests", self.stages(), f"{MARK} the run went on past the scope approval: {output}")
        return output

    def shown_and_not_stopped(self, path):
        """The scope approval names the file, and the automatic run goes on to the writers."""
        code, output = self.auto(*auto.NEW)
        self.assertIn(f"{path} is {REASON}", output, f"{MARK} {output}")
        self.assertIn("tests", self.stages(), f"{MARK} the run went on past the scope approval: {output}")

    def refined(self, sections, *paths):
        if paths:
            self.add(*paths)
        self.sections = sections
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("refine", "F001")
        flow = self.flow()
        flow.prepare(write=False)
        return flow


class AutomaticRunTest(ScopeMentionRun):
    def test_a_file_named_under_scope_stops_the_run_before_the_first_writing_call(self):
        self.add(PROPERTIES)
        self.sections = {"Scope": f"Change {legacy.PROD_PATH} and {PROPERTIES}."}
        self.stopped_for_the_file(PROPERTIES)

    def test_a_file_named_under_requirements_stops_the_run_before_the_first_writing_call(self):
        self.add(PROPERTIES)
        self.sections = {"Requirements": f"1. Set the port in `{PROPERTIES}`, then encode the path."}
        self.stopped_for_the_file(PROPERTIES)

    def test_a_bare_name_that_one_file_has_stops_the_run(self):
        self.add(PROPERTIES)
        self.sections = {"Requirements": "1. Set the port in application.properties."}
        self.stopped_for_the_file(PROPERTIES)

    def test_a_file_named_only_under_out_of_scope_does_not_stop_it(self):
        self.add(PROPERTIES)
        self.sections = {"Scope": f"Change {legacy.PROD_PATH}.", "Out of scope": f"Changing {PROPERTIES}."}
        self.not_stopped_for_it()

    def test_files_in_the_scope_do_not_stop_it(self):
        self.sections = {"Scope": f"Change {legacy.PROD_PATH} and {legacy.TEST_PATH}.",
                         "Requirements": "1. P.kt keeps the encoding.", "Acceptance criteria": "T.kt proves it."}
        self.not_stopped_for_it()

    def test_a_bare_name_that_two_workspace_files_share_does_not_stop_it(self):
        self.add(*SHARED)
        self.sections = {"Scope": f"Change {legacy.PROD_PATH}.", "Requirements": "1. Keep settings.yml as it is."}
        self.not_stopped_for_it()


    def test_a_file_the_specification_says_stays_as_it_is_does_not_stop_it(self):
        self.add(PROPERTIES)
        self.sections = {"Scope": f"Change {legacy.PROD_PATH}.", "Requirements": f"1. Make no change to {PROPERTIES}."}
        self.shown_and_not_stopped(PROPERTIES)

    def test_a_file_the_specification_only_reads_does_not_stop_it(self):
        self.add(PROPERTIES)
        self.sections = {"Requirements": f"1. Read the port from {PROPERTIES}."}
        self.shown_and_not_stopped(PROPERTIES)

    def test_a_file_a_task_may_change_is_shown_and_does_not_stop_it(self):
        other = legacy.PROD_PATH.replace("P.kt", "Other.kt")
        self.add(other)
        self.sections = {"Requirements": f"1. Encode the path as {other} does."}
        self.shown_and_not_stopped(other)


class ScopeApprovalTest(ScopeMentionRun):
    def test_the_files_are_found_on_a_refined_task(self):
        flow = self.refined({"Scope": f"Change {legacy.PROD_PATH} and {PROPERTIES}."}, PROPERTIES)
        self.assertEqual(list(scope_mentions.outside_scope(flow)), [PROPERTIES], MARK)

    def test_a_task_that_is_not_refined_has_none(self):
        self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual(list(scope_mentions.outside_scope(self.flow())), [], MARK)

    def test_scope_files_test_files_included_are_never_reported(self):
        flow = self.refined({"Scope": f"Change {legacy.PROD_PATH} and {legacy.TEST_PATH}."})
        self.assertEqual(list(scope_mentions.outside_scope(flow)), [], MARK)
        self.assertIsNone(app.Auto(typed=auto.TYPED).refusal(flow, "baseline", None, None), MARK)

    def test_the_automatic_refusal_names_the_file_at_the_scope_approval_only(self):
        flow = self.refined({"Requirements": f"1. Set the port in {PROPERTIES}."}, PROPERTIES)
        run = app.Auto(typed=auto.TYPED)
        reason = run.refusal(flow, "baseline", None, None)
        self.assertIsNotNone(reason, MARK)
        self.assertIn(PROPERTIES, reason, MARK)
        self.assertIn(REASON, reason, MARK)
        self.assertIsNone(run.refusal(flow, "plan", None, None), f"{MARK} only the scope approval")
        self.assertIsNone(run.refusal(flow, "baseline", None, None, asked=True), f"{MARK} the owner decides here")

    def test_the_scope_approval_names_the_file_and_the_two_ways_to_go_on(self):
        flow = self.refined({"Scope": f"Change {legacy.PROD_PATH} and {PROPERTIES}."}, PROPERTIES)
        text = views.approval_summary(flow, "baseline", flow.approval_value("baseline"))
        self.assertIn(PROPERTIES, text, f"{MARK} {text}")
        self.assertIn(REASON, text, f"{MARK} {text}")
        self.assertIn("no task may change it under [classification]", text, f"{MARK} {text}")
        self.assertIn("./verrun refine F001", text, f"{MARK} {text}")
        self.assertIn("only mentioned", text, f"{MARK} {text}")

    def test_the_scope_approval_says_nothing_more_when_no_file_is_outside(self):
        flow = self.refined({"Scope": f"Change {legacy.PROD_PATH}."})
        text = views.approval_summary(flow, "baseline", flow.approval_value("baseline"))
        self.assertNotIn(REASON, text, f"{MARK} {text}")

    def test_without_auto_the_owner_is_asked_as_before_and_reads_the_file_name(self):
        self.add(PROPERTIES)
        self.sections = {"Scope": f"Change {legacy.PROD_PATH} and {PROPERTIES}."}
        self.terminal, self.answer = True, "commit"
        self.cli("new", "bug", "Keep path encoding stable")
        summaries = [summary for kind, _, summary in self.asked if kind == "baseline"]
        self.assertTrue(summaries, f"{MARK} the scope approval was asked")
        self.assertIn(PROPERTIES, summaries[0] or "", MARK)
        self.assertIn("baseline", self.state()["approvals"], f"{MARK} the owner's yes approved the scope")
        self.assertIn("tests", self.stages(), f"{MARK} nothing new stopped the run")


if __name__ == "__main__":
    unittest.main()
