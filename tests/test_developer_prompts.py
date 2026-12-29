"""What the developer is told agrees with what the engine does with the answer.

Each test reads the prompt the engine builds, then gives the engine the answer that text leads to and the answer it
warns against. The agents and gates are scripted: no model, network or provider CLI is used.
"""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_prompts
from test_finding_edits import PROD, EditsFixture, finding
from verrun.core import Blocked
from verrun.intake import MOVED_BLOCK, apply_edit_contract
from verrun.rules import Rules
from verrun.workflow_verification import TESTS_FIRST

CREATED = "shop-dsl/src/main/kotlin/Total.kt"
FIRST = "fun total(values: List<Int>): Int = values.sum()\n"
BEFORE, AFTER = "Int = values.sum()", "Long = values.sumOf(Int::toLong)"
ANCHOR = "anchor changes in its text, also in files this task created. Only a file it lacks takes an empty before."
CRITERIA = "Meet every requirement and acceptance criterion, not only what the tests show."
KEEP = "Keep all others, including response fields and errors, unless the specification changes them."
DELETE = "Delete exactly the editable files listed in delete_files and leave no other file empty."
UPDATE = ("Request an exact test update only where an existing test contradicts the specification or plan, "
          "not because it fails.")
UNMET = "a new test that already passes there needs no production change, but an unmet requirement does."


def edit(path, before, after):
    return {"path": path, "before": before, "after": after}


class CreatedFileCorrectionTest(EditsFixture):
    """The scope and the file map still call the file new in a correction, but the candidate already holds it."""

    def corrected(self, *answers):
        """A review finding about a file the implementation created, corrected with these answers in turn."""
        self.providers.detail["implementation_files"] = [PROD, CREATED]
        answers, inner = list(answers), self.providers.invoke
        self.snapshots = []

        def invoke(role, model, prompt, cwd, schema):
            result = inner(role, model, prompt, cwd, schema)
            if result.data["stage"] == "implement":
                result.data["changes"].append(edit(CREATED, "", FIRST))
            elif result.data["stage"] == "correct":
                self.snapshots.append((cwd / CREATED).read_text())
                result.data["changes"] = [answers.pop(0)]
            return result

        self.providers.invoke = invoke
        flow = self.final_round([finding(f"{CREATED}:1 overflows for a large total", [CREATED])])
        _, error = self.drive(flow)
        self.finished(flow, error)
        self.assertEqual(flow.data["edits"][CREATED], FIRST.replace(BEFORE, AFTER))
        self.assertEqual(set(self.snapshots), {FIRST}, "the snapshot of a correction is the candidate")
        return self.after_first_review()

    def test_a_change_anchored_in_the_candidate_is_accepted_the_first_time(self):
        self.assertEqual(self.corrected(edit(CREATED, BEFORE, AFTER)), ["correct", "final-review"])
        self.assertIn(ANCHOR, self.prompts("correct")[0])
        self.assertNotIn(ANCHOR, self.prompts("implement")[0], "no candidate exists before the first implementation")

    def test_the_file_sent_as_new_again_costs_another_call(self):
        whole = edit(CREATED, "", FIRST.replace(BEFORE, AFTER))
        self.assertEqual(self.corrected(whole, edit(CREATED, BEFORE, AFTER)), ["correct", "correct", "final-review"])
        self.assertIn(f"Expected one exact anchor in {CREATED}", self.prompts("correct")[1])


class MoveAndDeleteTest(test_prompts.PromptFixture):
    SOURCE, TARGET = test_prompts.PROD_FILE, test_prompts.PROD_FILE.replace("Path.kt", "Encoder.kt")
    MOVE = {"op": "move_block", "source_path": SOURCE, "start": "fun encode() {\n", "end": "    done()\n}\n",
            "source_after": "", "path": TARGET, "before": "", "after": MOVED_BLOCK}

    def test_a_correction_names_the_move_once_and_never_the_anchors_of_an_earlier_one(self):
        for name in ("implement-correction", "current-implement-correction"):
            text = self.render(name).decode()
            self.assertEqual((text.count('from source_path to path, both approved, use op = "move_block"'),
                              text.count(MOVED_BLOCK)), (1, 1), name)
            self.assertNotIn("original inclusive anchors", text)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / self.SOURCE).parent.mkdir(parents=True)
            (root / self.SOURCE).write_text("val kept = 1\n" + self.MOVE["start"] + self.MOVE["end"])
            files = [self.SOURCE, self.TARGET]
            candidate = {item["path"]: item["content"] for item in apply_edit_contract(root, {}, [self.MOVE], files)}
            with self.assertRaisesRegex(Blocked, "one exact start anchor"):
                apply_edit_contract(root, candidate, [self.MOVE], files)
            back = {**self.MOVE, "source_path": self.TARGET, "path": self.SOURCE, "before": "val kept = 1\n",
                    "after": "val kept = 1\n" + MOVED_BLOCK, "source_after": "val moved = 1\n"}
            self.assertEqual(len(apply_edit_contract(root, candidate, [back], files)), 2)

    def test_every_listed_file_the_developer_may_edit_is_removed(self):
        old_test = test_prompts.TEST_FILE.replace("PathTest", "OldTest")
        detail = test_prompts.refinement(verification="preserve", implementation_files=[self.SOURCE, self.TARGET],
                                         test_files=[old_test], delete_files=[self.SOURCE, old_test])
        for stage in ("implement", "correct"):
            text = "\n\n".join(self.flow(detail=detail, plan=True).stage_wording(stage, detail["implementation_files"]))
            self.assertIn(DELETE, text)
            self.assertNotIn("Never leave a file empty", text, "a listed file is removed with an empty after")
        rules = Rules.__new__(Rules)
        rules.task = {"verification": "preserve", "test_files": []}
        rules.has_approval, rules.test_updates = lambda _: True, lambda: []
        rules.data = {"refinement": detail, "edits": {self.TARGET: "x\n", old_test: ""}}
        with self.assertRaisesRegex(Blocked, "Missing approved source deletion"):
            rules.require_approved_test_lines()
        rules.data["edits"][self.SOURCE] = ""
        rules.require_approved_test_lines()


class DeveloperCriteriaTest(test_prompts.PromptFixture):
    IMPLEMENT = ("implement", "current-implement", "implement-without-findings")
    CORRECT = ("implement-correction", "current-implement-correction")

    def test_the_criteria_decide_and_not_the_tests_alone(self):
        for name in self.IMPLEMENT + self.CORRECT:
            with self.subTest(variant=name):
                self.assertEqual(self.render(name).decode().count(CRITERIA), 1)

    def test_a_name_field_or_error_the_plan_does_not_mention_stays(self):
        for name in self.IMPLEMENT + self.CORRECT:
            with self.subTest(variant=name):
                self.assertIn(f"Use the public names and signatures of the approved plan. {KEEP}",
                              self.render(name).decode())

    def test_only_the_preserve_route_carries_its_own_rule(self):
        for route, count in (("red", 0), ("green", 0), ("preserve", 1)):
            for stage in ("implement", "correct"):
                flow = self.flow(detail=test_prompts.refinement(verification=route), plan=True)
                text = "\n\n".join(flow.stage_wording(stage, [test_prompts.PROD_FILE]))
                with self.subTest(route=route, stage=stage):
                    self.assertEqual(text.count("Keep all observable behavior"), count)
                    self.assertNotIn("For preserve", text)

    def test_a_correction_changes_an_existing_test_only_when_the_specification_says_so(self):
        for name in self.CORRECT:
            text = self.render(name).decode()
            self.assertIn(UPDATE, text)
            self.assertIn("unless a missing file or exact test update prevents a complete result. "
                          "Then use SCOPE_REQUIRED", text, "how to ask for it, or for a file, stays in the prompt")
        for name in self.IMPLEMENT:
            self.assertNotIn(UPDATE, self.render(name).decode())

    def test_a_new_test_that_already_passes_excuses_no_unmet_requirement(self):
        flow = self.flow(detail=test_prompts.refinement(verification="green"), plan=True)
        self.assertNotIn("unmet requirement", flow.wording("implement"), "nothing was run, so nothing is said")
        flow.data["gates"] = [{"gate": TESTS_FIRST, "outcome": "passed", "tests": 1, "suite": "PathTest",
                               "exit_code": 0}]
        text = flow.wording("implement")
        self.assertTrue(text.endswith(UNMET), text)


class EmptyAnswerTest(EditsFixture):
    def test_an_implementation_without_a_change_stops_whatever_its_reason(self):
        inner = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = inner(role, model, prompt, cwd, schema)
            if result.data["stage"] == "implement":
                result.data.update(changes=[], report="The new test already passes on the approved source.\n")
            return result

        self.providers.invoke = invoke
        flow = self.start()
        _, error = self.drive(flow)
        self.assertEqual((error.code, flow.data["stage"]), ("writer_no_changes", "IMPLEMENTATION"))
        self.assertEqual(self.providers.count("implement"), 1)


if __name__ == "__main__":
    unittest.main()
