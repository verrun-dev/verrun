"""What the prompts and role documents promise a model agrees with what the engine accepts and hands on.

Synthetic tasks with the scripted fake providers: no model, network or provider CLI is used.
"""
from pathlib import Path
import re
import sys
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_prompts
import test_test_updates
from verrun import core, intake, prompts
from verrun.core import Blocked

DEFAULTS = core.DOCUMENTS
WRITERS = {"tests", "implement", "correct"}


def section(number):
    """One numbered step of the refine prompt."""
    text = prompts.read("refine")
    found = re.search(rf"^{number}\. .*?(?=^\d\. |\Z)", text, re.MULTILINE | re.DOTALL)
    return found.group()


class RoleDocumentTest(test_prompts.PromptFixture):
    def setUp(self):
        super().setUp()
        self.roles = tomllib.loads((DEFAULTS / "verrun.toml").read_text())["roles"]

    def test_every_role_of_the_default_settings_has_its_document(self):
        for role, settings in self.roles.items():
            with self.subTest(role=role):
                self.assertTrue((DEFAULTS / settings["instructions"]).is_file())

    def test_no_default_role_document_is_unused(self):
        used = {settings["instructions"] for settings in self.roles.values()}
        self.assertEqual({f"agents/{path.name}" for path in (DEFAULTS / "agents").glob("*.md")}, used)

    def test_the_plan_tester_and_the_documentation_writer_have_a_remit_of_their_own(self):
        paths = {role: self.roles[role]["instructions"]
                 for role in ("tester", "test_writer", "developer", "documentation")}
        self.assertEqual(len(set(paths.values())), 4, paths)
        plan_tester = " ".join((DEFAULTS / paths["tester"]).read_text().split())
        self.assertIn("write no tests", plan_tester)
        self.assertIn("independent test strategy", plan_tester)

    def test_role_documents_leave_the_rules_of_a_route_to_the_stage(self):
        for path in (DEFAULTS / "agents").glob("*.md"):
            with self.subTest(document=path.name):
                self.assertNotRegex(path.read_text(), r"\b(RED|GREEN|preserve|marker|policies)\b")

    def test_a_project_document_replaces_the_plan_testers_and_leaves_the_test_writers(self):
        flow = self.flow("standard", test_prompts.refinement(), plan=True)
        for role in ("tester", "test_writer"):
            flow.cfg["roles"][role]["instructions"] = self.roles[role]["instructions"]
        for path in (self.root / ".verrun/agents").glob("*tester.md"):
            path.unlink()
        own = self.root / ".verrun/agents/plan-tester.md"
        own.write_text("The project's own plan tester.\n")
        review = flow.compact_prompt("review", "tester", {}, (), {})
        tests = flow.compact_prompt("tests", "test_writer", {}, (test_prompts.TEST_FILE,), {})
        self.assertIn("The project's own plan tester.", review)
        self.assertNotIn("The project's own plan tester.", tests)
        self.assertIn((DEFAULTS / "agents/tester.md").read_text(), tests)


class RefineWordingTest(unittest.TestCase):
    def test_the_placeholders_are_the_ones_the_engine_fills(self):
        self.assertEqual(set(re.findall(r"\$\{(\w+)\}", prompts.read("refine"))),
                         {"implementation_scope", "marker", "pipelines", "planned", "red_selector",
                          "red_update_selector", "test_scope", "unplanned"})

    def test_it_names_every_section_outcome_and_risk_that_needs_a_choice(self):
        self.assertIn(", ".join(intake.HEADINGS), section(3))
        self.assertIn('"## " heading', section(3))
        for outcome in intake.REFINEMENT["properties"]["outcome"]["enum"]:
            self.assertRegex(section(1), rf"\b{outcome}\b")
        for risk in ("security", "deep"):
            self.assertIn(f"set risk {risk}", section(7).replace("Set", "set"))

    def test_a_new_declaration_is_settled_before_preserve_and_preserve_before_red(self):
        text = section(4)
        self.assertIn("take the first that fits", text)
        order = [text.index(part) for part in ("a. Choose GREEN when the tests must name a declaration",
                                               'b. Only for registered kind refactor, default to verification = "preserve"',
                                               "c. Choose RED only for a reproducible behavior gap")]
        self.assertEqual(order, sorted(order))
        self.assertIn("This also holds for a refactor.", text)
        self.assertIn("Extracting an internal helper alone does not require naming it in tests", text)

    def test_refinement_checks_paths_without_narrowing_the_symbol_search(self):
        self.assertIn("Do not request absent or proposed files", section(2))
        self.assertIn("Search the whole snapshot", section(2))
        self.assertIn("existing writable CHANGELOG.md", section(5))

    def test_the_limits_are_the_ones_the_engine_enforces(self):
        self.assertIn(f"At most {intake.MAX_TEST_UPDATES} entries, each text at most {intake.MAX_TEST_UPDATE_LINES} "
                      f"lines and {intake.MAX_TEST_UPDATE_CHARS:,} characters", section(6))
        self.assertIn("Existing line changes require a pipeline with a plan stage: ${planned}.", section(6))
        self.assertIn("At most 16 entries per list, findings included", section(5))
        self.assertIn("At most 32,768 bytes", section(3))


class OutcomeTest(test_test_updates.Fixture):
    """The form the prompt gives for an answer that is not ready is one the engine accepts."""
    FORM = {"test_files": [], "implementation_files": [], "test_updates": [], "verification": "green",
            "red_suite": None}

    def refine(self, **detail):
        self.setUp()
        self.providers.detail = {**self.FORM, **detail}
        return self.run_quietly(self.flow.refine)

    def test_the_empty_form_is_accepted_for_every_outcome_but_ready(self):
        self.assertIn("Leave test_files, implementation_files and test_updates empty, set verification to green and "
                      "red_suite to null", section(8))
        for outcome in ("duplicate", "already_implemented", "needs_clarification"):
            with self.subTest(outcome=outcome):
                self.assertIsNone(self.refine(outcome=outcome))
                self.assertEqual(self.flow.data["stage"], "REFINED")
                self.assertEqual(self.flow.data["refinement"]["outcome"], outcome)

    def test_a_list_over_the_limit_is_refused_also_when_the_answer_asks_the_owner(self):
        for count, refused in ((16, False), (17, True)):
            with self.subTest(findings=count):
                error = self.refine(outcome="needs_clarification", findings=[f"P.kt:{n}" for n in range(count)])
                self.assertEqual(isinstance(error, Blocked), refused, error)

    def test_a_ready_answer_in_that_form_is_refused(self):
        self.assertIsInstance(self.refine(outcome="ready"), Blocked)


class HandoverTest(test_test_updates.Fixture):
    def test_the_plan_testers_report_is_the_test_writers_strategy(self):
        self.finished(self.whole_run())
        reports = [path.read_text() for path in self.flow.state.directory.rglob("report.md")
                   if "tester" in path.parent.name and "review" in path.parent.name]
        self.assertTrue(reports)
        strategy = self.prompt("tests").split("Independent test strategy:\n", 1)[1]
        self.assertTrue(any(strategy.startswith(report.strip()) for report in reports))


class StageWordingTest(test_prompts.PromptFixture):
    def test_every_call_is_told_that_the_answer_is_the_delivery_and_plan_mode_is_expected(self):
        for name in test_prompts.VARIANTS:
            with self.subTest(variant=name):
                text = self.render(name).decode()
                self.assertIn("the controller applies the changes in it to a copy", text)
                self.assertIn("write no plan file", text)

    def test_every_writer_and_no_one_else_reports_the_path_with_its_criteria(self):
        for name, (stage, *_) in test_prompts.VARIANTS.items():
            with self.subTest(variant=name):
                check = self.assertIn if stage in WRITERS else self.assertNotIn
                check("give each changed file one line with its path and the acceptance criteria and finding IDs",
                      self.render(name).decode())

    def test_only_the_red_route_asks_the_test_writer_for_a_marker(self):
        self.assertIn("Every test file you change needs the marker", self.render("tests-red").decode())
        for name in ("tests-green-with-plan", "tests-green-without-plan-stage", "tests-preserve"):
            self.assertNotIn("needs the marker", self.render(name).decode(), name)

    def test_missing_scope_has_one_answer_in_every_planning_text(self):
        for name in ("planning", "plan-files", "scope-request", "test-updates-plan", "plan"):
            self.assertIn("SCOPE_REQUIRED", prompts.read(name), name)
        self.assertIn("with plan_files empty", prompts.read("plan-files"))

    def test_the_planner_knows_what_the_reviewers_block_and_the_limits_of_a_writer(self):
        text = prompts.read("planning")
        self.assertIn("Reviewers block behavior that no planned or existing test would show", text)
        self.assertIn("behavior the change adds or fixes that no planned or existing test would show",
                      prompts.read("plan-review-notes"))
        self.assertNotIn("up to two", text)
        self.assertIn(f"at most {intake.MAX_EDIT_HUNKS} changes", text)
        for name in ("plan", "implement", "implement-correction"):  # a correction carries the implementation wording
            self.assertEqual(self.render(name).decode().count(f"{intake.MAX_EDIT_CHARS:,} characters"), 1, name)

    def test_a_note_cannot_change_what_the_two_writers_share(self):
        self.assertIn("a change of a public name, signature, error behavior or requirement is never a note",
                      prompts.read("plan-review-notes"))

    def test_the_final_review_checks_the_request_and_the_evidence_of_the_route_used(self):
        text = prompts.read("final-review-notes")
        for part in ("Check the whole request, not only the diff.", "give each acceptance criterion one line",
                     "Required behavior without such evidence is a blocking finding.",
                     "a proof that belongs to another one is not missing"):
            self.assertIn(part, text)

    def test_boundary_probes_follow_the_approved_contract_across_test_routes(self):
        for name in ("tests-red", "tests-green-with-plan", "tests-green-without-plan-stage", "tests-preserve"):
            text = self.render(name).decode()
            self.assertIn("a boundary case that could break a required rule", text)
            self.assertIn("existing test tools", text)
        self.assertNotIn("a boundary case", self.render("implement").decode())
        review = prompts.read("final-review-notes")
        self.assertIn("one counterexample", review)
        self.assertIn("method calls alone", review)
        self.assertIn("within scope", review)

    def test_a_rereview_gives_status_in_its_field_and_keeps_the_report_for_its_reader(self):
        text = prompts.read("rereview-earlier")
        self.assertIn("Give its status in previous_findings", text)
        self.assertNotIn("say in your report", text)

    def test_the_sentence_about_a_run_before_implementation_is_the_last_one_alone(self):
        for name in ("implement", "final-review-test-route"):
            with self.subTest(file=name):
                whole, cut = prompts.read(name), prompts.read(name, last_sentence=False)
                self.assertIn("before implementation", whole[len(cut):])
                self.assertNotIn("before implementation", cut)


if __name__ == "__main__":
    unittest.main()
