"""F038: existing test lines change only as exact replacements a person approved, and only the engine makes them.

The workflow runs with scripted fake providers and gates: no model, network or CLI is used.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run
import test_verrun
from verrun import main as app, progress, views
from verrun.core import Blocked
from verrun.intake import added_lines, only_adds_lines, validate_test_updates, with_test_updates
from verrun.rules import OWNER

MARK = "[F038 regression]"
PATH, PROD = test_verrun.TEST_PATH, test_verrun.PROD_PATH
OLD = """class T {
    @Test
    fun total() = assertEquals(1, total())

    @Test
    fun other() = assertEquals(2, other())
}
"""
BEFORE = "    fun total() = assertEquals(1, total())"
AFTER = "    fun total() = assertEquals(3, total())"
UPDATE = {"path": PATH, "before": BEFORE, "after": AFTER, "reason": "Requirement 1 changes the total"}
ADDED = '\n    @Test\n    fun added() = assertEquals(4, added(), "[F001 regression]")\n'
END = "    fun other() = assertEquals(2, other())\n"
ADDITION = {"path": PATH, "before": END, "after": END + ADDED}


class TextRulesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(__import__("tempfile").TemporaryDirectory())).resolve()
        (self.root / "t").mkdir()
        self.file = self.root / "t/T.kt"
        self.file.write_text(OLD)

    def check(self, *updates, tests=("t/T.kt",)):
        validate_test_updates(self.root, list(tests), [{**UPDATE, "path": "t/T.kt", **item} for item in updates])

    def refused(self, *updates, why, **options):
        with self.assertRaisesRegex(Blocked, why, msg=f"{MARK} refused: {updates}"):
            self.check(*updates, **options)

    def test_an_exact_replacement_changes_those_lines_and_nothing_else(self):
        self.check({})
        self.assertEqual(with_test_updates("T.kt", OLD, [UPDATE]), OLD.replace(BEFORE, AFTER))
        for extra in ("\n", ""):  # a last line break in a text changes nothing
            item = {**UPDATE, "before": BEFORE + "\n", "after": AFTER + extra}
            self.assertEqual(with_test_updates("T.kt", OLD, [item]), OLD.replace(BEFORE, AFTER))

    def test_several_replacements_are_made_in_one_pass_whatever_their_order(self):
        second = {**UPDATE, "before": END, "after": "    // two lines\n" + END}
        for items in ([UPDATE, second], [second, UPDATE]):
            self.assertEqual(with_test_updates("T.kt", OLD, items),
                             OLD.replace(BEFORE, AFTER).replace(END, "    // two lines\n" + END))

    def test_the_old_lines_are_whole_lines_that_are_there_once(self):
        for before in ("assertEquals(1, total())", BEFORE.strip(), BEFORE[:-1], "    @Test", "    fun gone() = Unit"):
            self.refused({"before": before}, why="exactly once")

    def test_replacements_do_not_overlap(self):
        self.refused({}, {"before": "    @Test\n" + BEFORE, "after": "    @Test\n    fun x() = Unit"}, why="overlap")

    def test_a_test_is_not_removed_and_a_change_changes_something(self):
        for after in ("", "\n", "   ", "\n\n"):
            self.refused({"after": after}, why="not blank|1 to 40 lines")
        self.refused({"after": BEFORE}, why="same as the old ones")

    def test_text_that_would_not_be_read_as_it_is_written_is_refused(self):
        for hidden in ("\r", "\x1b[2K", "\u202e", "\u200b", "\u2066", "\x00", "\u2028", "\xa0", "\ue000", "\u3164", "\ufe0f"):
            self.refused({"after": AFTER + hidden + "x"}, why="plain text")
            self.refused({"reason": "why " + hidden}, why="reason")
        self.refused({"after": AFTER + " "}, why="trailing space")
        self.refused({"after": AFTER + " // " + "sk-" + "a1" * 12}, why="credential-shaped")
        self.refused({"reason": ""}, why="reason")
        self.refused({"reason": "two\nlines"}, why="reason")

    def test_lines_that_the_whitespace_check_of_green_refuses_are_refused_here(self):
        for after in ("  \tx", "    \t\tx", "=======", "<<<<<<< a", ">>>>>>>"):
            self.refused({"after": after}, why="git diff --check")
        self.refused({"before": "}", "after": "} // end\n\n"}, why="new blank line at the end")
        self.check({"after": "\t\tx"}, {"before": "}", "after": "\t  }"})
        self.file.write_text("fun a()\n  \tkept\n}\n\n")
        self.check({"before": "fun a()\n  \tkept", "after": "fun b()\n  \tkept"})  # git looks at the changed lines only
        self.check({"before": "  \tkept\n}", "after": "  \tkept\n  // end\n}"})
        for after in ("  \tkept\n  \tkept", "fun b()\n  \tkept\n  \tkept", "x\n  \tkept\nfun a()\n  \tkept"):
            self.refused({"before": "fun a()\n  \tkept", "after": after}, why="git diff --check")
        self.refused({"before": "  \tkept", "after": "  \tkept\n  \tkept"}, why="git diff --check")
        self.refused({"before": "}\n", "after": "} // end\n\n\n"}, why="new blank line at the end")

    def test_a_file_with_other_line_breaks_is_refused_and_not_rewritten(self):
        self.file.write_bytes(OLD.replace("\n", "\r\n").encode())
        self.refused({}, why="plain line breaks")
        self.file.write_bytes(OLD.encode() + b"\xff")
        self.refused({}, why="UTF-8")

    def test_only_an_existing_approved_test_file_can_change(self):
        self.refused({}, tests=("t/Other.kt",), why="not an existing, approved test file")
        self.refused({"path": "t/New.kt"}, tests=("t/New.kt",), why="not an existing, approved test file")

    def test_the_size_is_one_a_person_can_read(self):
        self.refused(*[{}] * 6, why="At most 5")
        self.refused({"after": "\n".join(["x"] * 41)}, why="1 to 40 lines")
        self.check({"after": "\n".join(["x"] * 40)})
        self.check({"after": "\n".join(["x"] * 40) + "\n"})
        self.refused({"after": "x" * 2001}, why="at most 2000")

    def test_added_lines_are_told_from_changed_ones(self):
        self.assertTrue(only_adds_lines(OLD, OLD.replace(END, END + ADDED)))
        for changed in (OLD.replace(BEFORE, AFTER), OLD.replace(BEFORE + "\n", ""), OLD.replace(BEFORE, BEFORE + " ")):
            self.assertFalse(only_adds_lines(OLD, changed))
        first, *rest = OLD.splitlines(keepends=True)
        self.assertFalse(only_adds_lines(OLD, "".join([*rest, first])), "the same lines in another order")
        self.assertFalse(only_adds_lines(OLD, OLD.replace("    @Test\n", "", 1)), "one of two equal lines is gone")
        self.assertEqual(added_lines(OLD, OLD.replace(END, END + ADDED)), ADDED.removesuffix("\n").split("\n"))


class Providers(test_verrun.FakeProviders):
    """Answers with the updates in the refinement, one added test, and what a test scripts for a stage."""

    def __init__(self):
        super().__init__()
        self.detail, self.script, self.prompts = {}, {}, []
        self.one_at_a_time = threading.Lock()  # two plan reviews run at once, and invoke swaps shared globals

    def invoke(self, *call):
        with self.one_at_a_time:
            return self.answer(*call)

    def answer(self, role, model, prompt, cwd, schema):
        original = test_verrun.OLD_TEST, test_verrun.expected_test
        stage = json.loads(prompt.split("identity fields: ", 1)[1].splitlines()[0])["stage"]
        self.prompts.append((stage, role, prompt, (cwd / PATH).read_text()))
        # The shared fake asserts its own fixture text; here the snapshot is recorded instead.
        test_verrun.OLD_TEST, test_verrun.expected_test = (cwd / PATH).read_text(), lambda _: (cwd / PATH).read_text()
        try:
            if stage == "tests":
                result = super().invoke(role, model, prompt.replace('"stage": "tests"', '"stage": "plan"'), cwd, schema)
                result.data["stage"] = "tests"
                self.calls[-1] = (stage, role, cwd)
                result.data["changes"] = [ADDITION]
            else:
                result = super().invoke(role, model, prompt, cwd, schema)
        finally:
            test_verrun.OLD_TEST, test_verrun.expected_test = original
        if stage == "refine":
            result.data["refinement"].update(self.detail)
        if answers := self.script.get(stage):
            result.data.update(answers.pop(0))
        return result


class Gates:
    """RED and GREEN that record the test file and production text they were given."""

    def __init__(self):
        self.seen, self.green_results, self.suite = [], [], "pkg.T"

    def red(self, task, workspace, evidence):
        self.seen.append(("red", (workspace / PATH).read_text(), (workspace / PROD).read_text()))
        return [{"gate": "RED", "passed": True, "tests": 2}]

    def green(self, task, workspace, evidence, before, edited):
        self.seen.append(("green", (workspace / PATH).read_text(), (workspace / PROD).read_text()))
        failing = self.green_results.pop(0) if self.green_results else None
        return [{"gate": "GREEN", "passed": failing is None, "tests": 2, **({"failure_details": [
            {"suite": self.suite, "test": name, "type": "AssertionError", "message": "expected 3"} for name in failing]}
            if failing else {})}]


class Fixture(unittest.TestCase):
    git, load, confirm = (getattr(test_verrun.WorkflowTest, name) for name in ("git", "load", "confirm"))
    flow = test_verrun.WorkflowTest.flow

    def setUp(self):
        with patch.object(test_verrun, "OLD_TEST", OLD):
            test_verrun.WorkflowTest.setUp(self)
        self.providers, self.quality = Providers(), Gates()
        self.providers.detail = {"test_updates": [dict(UPDATE)]}

    def run_quietly(self, step):
        self.output = StringIO()
        with redirect_stdout(self.output):
            try:
                return step()
            except Blocked as error:
                return error

    def planned(self):
        self.run_quietly(self.flow.refine)
        self.flow.approve("baseline", self.confirm)
        return self.run_quietly(self.flow.advance)

    def whole_run(self):
        error = self.planned()
        self.assertIsNone(error, f"{MARK} {error}")
        self.flow.approve("plan", self.confirm)
        return self.run_quietly(self.flow.advance)

    def finished(self, error):
        self.assertIsNone(error, f"{MARK} {error}")
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED")

    def prompt(self, stage, nth=0):
        return [prompt for name, _, prompt, _ in self.providers.prompts if name == stage][nth]

    def stages(self):
        return [stage for stage, *_ in self.providers.prompts]


FULL = OLD.replace(BEFORE, AFTER).replace(END, END + ADDED)


class WorkflowTest(Fixture):
    def test_red_sees_the_old_lines_and_green_the_approved_ones(self):
        self.finished(self.whole_run())
        self.assertEqual([(gate, text) for gate, text, _ in self.quality.seen],
                         [("red", OLD.replace(END, END + ADDED)), ("green", FULL)])
        self.assertEqual((self.root / PATH).read_text(), OLD, "the owner's file is untouched")
        self.assertIn("made in " + PATH, self.output.getvalue())
        snapshots = {stage: text for stage, _, _, text in self.providers.prompts}
        self.assertEqual((snapshots["tests"], snapshots["implement"], snapshots["final-review"]), (OLD, FULL, FULL))
        summary = self.prompt("final-review")
        self.assertIn("RED before the fix", summary, f"{MARK} the RED evidence is found although the file changed after it")
        self.flow.approve("final", self.confirm)
        self.assertEqual(self.flow.data["stage"], "COMPLETED")
        self.assertIn("-" + BEFORE, (self.state_path / "candidate.diff").read_text())

    def test_everyone_who_plans_writes_or_judges_gets_the_exact_lines(self):
        self.finished(self.whole_run())
        for stage, own in (("plan", "declare such a file as change_tests"), ("review", "return verdict BLOCKED"),
                           ("tests", "The snapshot still has the old lines"), ("implement", "Never bend production"),
                           ("final-review", "such as an early return")):
            for text in (BEFORE, AFTER, UPDATE["reason"], own):
                self.assertIn(text, self.prompt(stage), f"{MARK} {stage}")

    def test_a_task_without_updates_has_the_same_prompts_scope_and_task_as_before(self):
        for value in ([], None):
            with self.subTest(value=value):
                self.setUp()
                self.providers.detail = {} if value is None else {"test_updates": value}
                self.finished(self.whole_run())
                self.assertEqual(self.quality.seen[1][1], OLD.replace(END, END + ADDED))
                self.assertNotIn("test_updates", {**self.flow.task, **self.flow.data["refinement"],
                                                  **self.flow.data["approvals"]["baseline"]["binding"]["scope"]})
                self.assertFalse([stage for stage, _, prompt, _ in self.providers.prompts
                                  if "exact changes of existing test lines" in prompt])

    def test_the_approval_is_bound_to_the_exact_lines(self):
        self.run_quietly(self.flow.refine)
        self.flow.approve("baseline", self.confirm)
        binding = self.flow.data["approvals"]["baseline"]["binding"]
        self.assertEqual(binding["scope"]["test_updates"], [UPDATE])
        self.flow.data["refinement"]["test_updates"] = [{**UPDATE, "after": AFTER.replace("3", "0")}]
        self.assertFalse(self.flow.has_approval("baseline"), f"{MARK} another text is not approved")

    def test_no_automatic_actor_can_approve_the_lines_at_the_first_or_at_a_new_baseline(self):
        self.run_quietly(self.flow.refine)
        for stale in (False, True):
            with self.subTest(stale=stale):
                if stale:
                    self.flow.data["stale"] = True
                with self.assertRaisesRegex(Blocked, "A person approves a change of existing test lines"):
                    self.flow.approve("baseline", self.confirm, actor="automatic · x")
                self.assertEqual(self.flow.data["approvals"], {})
        seen = []
        self.assertTrue(self.flow.approve("baseline", lambda kind, binding: seen.append((kind, binding)) or True))
        self.assertEqual(seen[0][0], "new source baseline")
        self.assertEqual(seen[0][1]["scope"]["test_updates"], [UPDATE], f"{MARK} the new baseline shows them too")
        self.assertEqual(self.flow.data["approvals"]["baseline"]["actor"], OWNER)

    def test_a_low_risk_task_with_updates_gets_the_pipeline_with_a_plan(self):
        self.providers.detail.update(risk="low", pipeline="fast")
        self.run_quietly(self.flow.refine)
        self.assertEqual(self.flow.pipeline, "standard")
        self.assertIn("the specification changes existing test lines", self.output.getvalue())

        self.setUp()
        self.providers.detail.update(risk="low")
        error = self.run_quietly(lambda: self.flow.refine(pipeline="fast"))
        self.assertIn("the specification changes existing test lines", str(error), f"{MARK} also when the owner names fast")

    def test_a_specification_that_is_not_ready_changes_no_lines_and_keeps_its_answer(self):
        self.providers.detail["outcome"] = "needs_clarification"
        self.assertIsNone(self.run_quietly(self.flow.refine))
        self.assertEqual((self.flow.data["refinement"]["outcome"], self.flow.test_updates()), ("needs_clarification", []))

    def test_an_invalid_change_is_refused_at_the_refinement_and_at_a_new_baseline(self):
        self.providers.detail["test_updates"][0]["before"] = "    fun gone() = Unit"
        error = self.run_quietly(self.flow.refine)
        self.assertIn("exactly once", str(error), f"{MARK} the workflow checks the lines")
        self.assertIn("--retry-agent", str(error), f"{MARK} and a resume would replay the answer")
        self.setUp()
        self.providers.detail = {"test_updates": [{**UPDATE, "after": "  \tx"}]}
        error = self.run_quietly(self.flow.refine)
        self.assertIn("git diff --check", str(error))
        self.assertIn("--retry-agent", str(error), f"{MARK} for every such refusal")
        self.setUp()
        self.run_quietly(self.flow.refine)
        self.flow.data["refinement"]["test_updates"] = [{**UPDATE, "after": AFTER + " "}]
        self.flow.data["stale"] = True
        self.assertFalse(self.run_quietly(lambda: self.flow.approve("baseline", self.fail)), f"{MARK} nobody is asked")
        self.assertEqual(self.flow.data["stage"], "BACKLOG")

    def test_a_plan_may_change_lines_only_in_a_file_with_approved_changes(self):
        files = [{"path": PATH, "change": "change_tests"}, {"path": PROD, "change": "modify"}]
        for updates, stopped in (([dict(UPDATE)], False), ([], True)):
            with self.subTest(updates=len(updates)):
                self.setUp()
                self.providers.detail = {"test_updates": updates}
                self.providers.script = {"plan": [{"plan_files": files}]}
                error = self.planned()
                self.assertEqual(isinstance(error, Blocked), stopped, f"{MARK} {error}")
                if stopped:
                    self.assertIn("say in the specification which of them must change", str(error))

    def test_a_proposal_that_repeats_or_splits_the_old_lines_is_refused_before_red(self):
        for updated, before, after in ((UPDATE, BEFORE + "\n", BEFORE + "\n" + BEFORE + "\n"),
                                       ({**UPDATE, "before": "    @Test\n" + BEFORE, "after": "    @Test\n" + AFTER},
                                        "    @Test\n" + BEFORE, "    @Test\n    @Slow\n" + BEFORE)):
            with self.subTest(after=after):
                self.setUp()
                self.providers.detail = {"test_updates": [updated]}
                self.providers.script = {"tests": [{"changes": [{"path": PATH, "before": before, "after": after}, ADDITION]}]}
                self.finished(self.whole_run())
                self.assertEqual([gate for gate, *_ in self.quality.seen], ["red", "green"], f"{MARK} no RED was spent")
                self.assertIn("exactly once", self.prompt("tests", 1), f"{MARK} and the writer is told why")

    def test_a_writer_still_cannot_change_a_line_not_even_as_approved(self):
        for before, after in ((BEFORE, AFTER), ("    fun other()", "    fun another()")):
            with self.subTest(after=after):
                self.setUp()
                self.providers.script = {"tests": [{"changes": [{"path": PATH, "before": before, "after": after}, {
                    **ADDITION, "before": "}\n", "after": ADDED + "}\n"}]}]}
                self.finished(self.whole_run())
                self.assertIn("Test-first proposals may only add lines", self.prompt("tests", 1))
                self.assertEqual(self.quality.seen[-1][1], FULL)

    def test_a_green_only_task_may_need_no_new_test(self):
        self.providers.detail.update(verification="green", red_suite=None)
        self.providers.script = {"tests": [{"changes": []}]}
        self.finished(self.whole_run())
        self.assertEqual([(gate, text) for gate, text, _ in self.quality.seen], [("green", OLD.replace(BEFORE, AFTER))])

    def test_an_empty_answer_is_still_refused_on_the_red_route(self):
        self.providers.script = {"tests": [{"changes": []}]}
        self.assertIn("proposed no file changes", str(self.whole_run()))
        self.assertNotIn("return changes as an empty list and say so", self.prompt("tests"), f"{MARK} nor is it offered")

    def test_an_empty_answer_is_taken_after_a_refused_proposal(self):
        self.providers.detail.update(verification="green", red_suite=None)
        self.providers.script = {"tests": [{"changes": [{"path": PATH, "before": BEFORE, "after": AFTER}]}, {"changes": []}]}
        self.finished(self.whole_run())
        self.assertEqual(self.quality.seen[-1][1], OLD.replace(BEFORE, AFTER))

    def test_an_empty_answer_does_not_answer_a_review_that_wants_other_tests(self):
        self.providers.detail.update(verification="green", red_suite=None)
        self.providers.script = {"tests": [{}, {"changes": []}],
                                 "final-review": [{"verdict": "CHANGES_REQUIRED", "test_changes_required": True}]}
        self.assertIn("proposed no file changes", str(self.whole_run()))
        offer = "return changes as an empty list and say so"
        self.assertEqual([offer in self.prompt("tests", nth) for nth in (0, 1)], [True, False])

    def test_a_reviewer_who_calls_a_change_wrong_stops_the_task_with_the_way_on(self):
        for stage in ("review", "final-review"):
            with self.subTest(stage=stage):
                self.setUp()
                self.providers.script = {stage: [{"verdict": "BLOCKED"}]}
                error = self.planned() if stage == "review" else self.whole_run()
                self.assertIn("correct .verrun/local/tasks/F001/SPEC.md and run", str(error))
                self.assertIn("approve F001 --baseline", str(error))

    def test_a_new_baseline_that_reuses_the_evidence_still_finds_the_red(self):
        self.finished(self.whole_run())
        self.flow.data["stale"] = True
        self.finished(self.whole_run_again())
        self.assertEqual([gate for gate, *_ in self.quality.seen], ["red", "green"], "fixture: the evidence is reused")
        self.assertNotIn("no approved result from before the fix", self.flow.quality_summary())

    def whole_run_again(self):
        self.assertTrue(self.run_quietly(lambda: self.flow.approve("baseline", self.confirm)))
        self.assertIsNone(self.run_quietly(self.flow.advance))
        self.flow.approve("plan", self.confirm)
        return self.run_quietly(self.flow.advance)

    def test_tests_sent_back_by_a_review_get_the_approved_lines_again(self):
        for verification in ("red", "green"):
            with self.subTest(verification=verification):
                self.setUp()
                self.providers.detail.update(verification=verification, red_suite="pkg.T" if verification == "red" else None)
                # The corrected test differs, or the saved evidence of the same candidate would be used again.
                better = {**ADDITION, "after": END + ADDED.replace("4", "5")}
                self.providers.script = {"final-review": [{"verdict": "CHANGES_REQUIRED", "test_changes_required": True}],
                                         "tests": [{}, {"changes": [better]}]}
                self.finished(self.whole_run())
                snapshots = [text for stage, _, _, text in self.providers.prompts if stage == "tests"]
                self.assertEqual(snapshots, [OLD, OLD], f"{MARK} the writer always starts from the old lines")
                self.assertNotIn("-" + BEFORE, self.prompt("tests", 1), f"{MARK} and is not blamed for the engine's change")
                expected = ["red", "green"] * 2 if verification == "red" else ["green"] * 2
                self.assertEqual([gate for gate, *_ in self.quality.seen], expected)
                self.assertEqual([text for gate, text, _ in self.quality.seen if gate == "green"],
                                 [FULL, FULL.replace("(4, added", "(5, added")])
                self.assertTrue(all(BEFORE in text for gate, text, _ in self.quality.seen if gate == "red"))

    def test_a_wrong_approved_line_stops_for_the_owner_on_both_routes(self):
        for verification in ("red", "green"):
            with self.subTest(verification=verification):
                self.setUp()
                self.providers.detail.update(verification=verification, red_suite="pkg.T" if verification == "red" else None)
                self.quality.green_results = [["total()"]]
                self.providers.script = {"correct": [{"changes": [], "report": "total() expects 3, the specification says 2"}]}
                error = self.whole_run()
                self.assertIsInstance(error, Blocked, f"{MARK} the task stops")
                self.assertIn("approved with the scope is wrong (total())", str(error))
                self.assertIn("approve F001 --baseline", str(error))
                self.assertEqual(self.stages().count("tests"), 1, f"{MARK} no test writer is asked: none may change it")
                self.assertIn("the task then stops for the owner", self.prompt("correct"))

    def test_a_failure_of_a_new_test_in_the_same_file_is_not_put_on_the_approved_lines(self):
        self.quality.green_results = [["added()"]]
        self.providers.script = {"correct": [{"changes": [], "report": "added() is wrong"}]}
        self.assertIn("proposed no file changes", str(self.whole_run()), f"{MARK} on the RED route the fix must change")

    def test_a_failing_test_is_matched_by_its_own_name_in_every_report_form(self):
        self.finished(self.whole_run())
        old = "class T:\n    def test_total(self):\n        self.assertEqual(1, price())\n"
        (self.root / PATH).write_text(old)
        self.flow.data["before_updates"] = {PATH: old + "\n    def test_new(self):\n        self.assertEqual(2, other())\n"}
        for name, existed in (("T.test_total", True), ("T.test_total (i=1)", True), ("T.test_total [a b]", True),
                              ("test_total()", True), ("test_total$shop_dsl()", True), ("T.test_new", False),
                              ("price()", True), ("other()", False), ("T.test_tot", False), ("()", False)):
            self.assertEqual(self.flow.in_updated_tests([{"suite": "pkg.T", "test": name}]), existed, f"{MARK} {name}")
        self.flow.data["before_updates"][PATH] += "    def price(self):\n"
        self.assertFalse(self.flow.in_updated_tests([{"suite": "pkg.T", "test": "price()"}]), f"{MARK} may be a new test")
        self.assertFalse(self.flow.in_updated_tests([{"suite": "pkg.U", "test": "T.test_total"}]), f"{MARK} another file")
        self.assertFalse(self.flow.in_updated_tests([{"suite": "pkg.T", "test": "T.test_total"},
                                                     {"suite": "pkg.T", "test": "T.test_new"}]), f"{MARK} not all of them")

    def test_the_candidate_is_held_to_the_approved_file_before_green_and_at_the_final_approval(self):
        self.finished(self.whole_run())
        edits = self.flow.data["edits"]
        for text in (FULL.replace("(3, total", "(0, total"), FULL.replace(END, ""), OLD):
            with self.subTest(text=text):
                edits[PATH] = text
                with self.assertRaisesRegex(Blocked, "is not the approved test file"):
                    self.flow.require_approved_test_lines()
        edits[PATH] = FULL
        other = "shop-dsl/src/test/kotlin/Other.kt"
        (self.root / other).write_text("one\ntwo\n")
        self.flow.task["test_files"] = [PATH, other]
        for text, held in (("one\nand\ntwo\n", False), ("one\n2\n", True)):
            edits[other] = text
            if held:
                with self.assertRaisesRegex(Blocked, "Other.kt is not the approved test file"):
                    self.flow.require_approved_test_lines()
            else:
                self.flow.require_approved_test_lines()
        (self.root / other).unlink()
        del edits[other]
        self.flow.task["test_files"] = [PATH]
        edits[PATH] = OLD
        self.flow.data.update(stage="GREEN_VERIFICATION")
        error = self.run_quietly(self.flow.advance)
        self.assertIn("is not the approved test file", str(error))
        with patch.object(self.flow, "require_approved_test_lines", side_effect=Blocked("held")) as held:
            self.flow.data.update(stage="FINAL_APPROVAL_REQUIRED")
            edits[PATH] = FULL
            with self.assertRaisesRegex(Blocked, "held"):
                self.flow.approve("final", self.confirm)
            held.assert_called_once()

    def test_an_interruption_after_the_lines_are_made_does_not_make_them_twice(self):
        say = progress.say

        def interrupt(text):
            say(text)
            if "The approved changes of existing test lines are made" in text:
                raise KeyboardInterrupt

        self.assertIsNone(self.planned())
        self.flow.approve("plan", self.confirm)
        with patch.object(progress, "say", interrupt), redirect_stdout(StringIO()), self.assertRaises(KeyboardInterrupt):
            self.flow.advance()
        self._flow = self.load()
        self.finished(self.run_quietly(self.flow.advance))
        self.assertEqual(self.quality.seen[-1][1], FULL)

    def test_a_new_refinement_or_baseline_forgets_the_lines_that_were_made(self):
        self.finished(self.whole_run())
        self.assertIn("before_updates", self.flow.data)
        self.flow.data["stale"] = True
        self.assertTrue(self.run_quietly(lambda: self.flow.approve("baseline", self.confirm)))
        self.assertNotIn("before_updates", self.flow.data)
        self.assertEqual(self.flow.task["test_updates"], [UPDATE])
        self.flow.data["before_updates"] = {PATH: None}
        self.run_quietly(self.flow.require_refinement)
        self.assertNotIn("before_updates", self.flow.data)
        self.assertNotIn("test_updates", self.flow.task)


class TerminalTest(test_auto_run.AutoRun):
    UPDATE = {"path": PATH, "before": "    companion object {", "after": "    internal companion object {",
              "reason": "Requirement 2 hides it"}

    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="normal", pipeline="standard", test_updates=[dict(self.UPDATE)])

    def shown(self, text):
        for line in (f"1. {PATH}: Requirement 2 hides it", "-    companion object {", "+    internal companion object {",
                     " class T {"):
            self.assertIn(line, text, f"{MARK} the owner sees the change as a diff with its place")

    def test_an_automatic_run_shows_the_lines_and_stops_before_the_scope_approval(self):
        for terminal in (False, True):
            with self.subTest(terminal=terminal):
                self.setUp()
                self.terminal = terminal
                code, output = self.auto(*test_auto_run.NEW)
                self.assertEqual((code, self.asked, self.actors(), self.stages()), (app.STOPPED, [], {}, ["refine"]), output)
                self.assertIn("stopped before this approval: the specification changes existing test lines, which a "
                              "person approves", output)
                self.assertIn("./verrun approve F001", output)
                self.shown(output)
                self.tearDown()

    def test_the_owner_sees_the_lines_at_the_scope_and_at_a_new_baseline_and_in_show(self):
        self.registered()
        self.ok("approve", "F001")
        kind, _, summary = self.asked[-1]
        self.assertEqual(kind, "baseline")
        self.shown(summary)
        self.shown(self.ok("show", "F001"))
        self.assertEqual(json.loads(self.ok("show", "F001", "--json"))["test_updates"], [self.UPDATE])
        (self.root / "consumer-tests/src/fixture.kt").write_text("the owner went on\n")
        self.cli("resume", "F001")
        self.ok("approve", "F001", "--baseline")
        kind, _, summary = self.asked[-1]
        self.assertEqual(kind, "new source baseline")
        self.shown(summary)

    def test_lines_that_cannot_be_shown_cannot_be_approved(self):
        self.registered()
        with patch.object(views, "test_update_lines", side_effect=Blocked("no")):
            code, output = self.cli("approve", "F001")
        self.assertEqual((self.asked, self.actors()), ([], {}), output)
        self.assertIn("could not be shown, so they cannot be approved", output)


if __name__ == "__main__":
    unittest.main()
