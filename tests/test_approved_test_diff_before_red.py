"""An approved change of an existing test can itself be the RED proof: the engine makes it before RED.

A change of existing test lines whose new lines carry the task's RED marker in an assertion message is made before
RED, so the changed test fails on the unchanged production code and no second test of the same behavior is
needed. The RED proof belongs to the exact test text that ran, and GREEN is held to it.

Two kinds of tests. The workflow tests run with scripted fake providers and gates, as test_test_updates does. The
shipping test is whole: fake models, and real Git, python3 and the engine's unittest runner for RED and GREEN.
"""
import json
from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_python_project
import test_test_updates as updates
from verrun import views
from verrun.core import Blocked
from verrun.intake import HEADINGS
from verrun.providers import AgentResult, ProcessResult

MARK = "[approved test diff before RED]"
RED_MARKER = "[F001 regression]"
PATH, OLD, BEFORE, END, ADDED = updates.PATH, updates.OLD, updates.BEFORE, updates.END, updates.ADDED
AFTER = f'    fun total() = assertEquals(3, total(), "{RED_MARKER} the total")'
MARKED = {**updates.UPDATE, "after": AFTER}
OTHER_BEFORE = END.removesuffix("\n")
OTHER_AFTER = "    fun other() = assertEquals(5, other())"
UNMARKED = {"path": PATH, "before": OTHER_BEFORE, "after": OTHER_AFTER, "reason": "Requirement 2 changes the other"}
CHANGED = OLD.replace(BEFORE, AFTER)


class Marked(updates.Fixture):
    """A task whose one approved change carries the RED marker, and a test writer that adds nothing."""

    def setUp(self):
        super().setUp()
        self.providers.detail = {"test_updates": [dict(MARKED)]}
        self.providers.script = {"tests": [{"changes": []}]}

    def gates(self):
        return [(gate, text) for gate, text, _ in self.quality.seen]


class BeforeRedTest(Marked):
    def test_the_changed_test_is_the_red_proof_and_no_new_test_is_needed(self):
        self.finished(self.whole_run())
        self.assertEqual(self.gates(), [("red", CHANGED), ("green", CHANGED)],
                         f"{MARK} RED and GREEN run the same test text, with the approved change and nothing added")
        self.assertIn(f"that carry {RED_MARKER} are made before RED in {PATH}", self.output.getvalue())
        self.assertNotIn("existing test lines are made in", self.output.getvalue(), f"{MARK} and not a second time")
        self.assertEqual((self.root / PATH).read_text(), OLD, "the owner's file is untouched")
        self.assertIn("return changes as an empty list and say so", self.prompt("tests"),
                      f"{MARK} the test writer is told that the changed lines can be enough")
        self.assertIn("RED before the fix", self.prompt("final-review"), f"{MARK} the reviewer gets the RED evidence")
        self.flow.approve("final", self.confirm)
        self.assertEqual(self.flow.data["stage"], "COMPLETED")
        diff = (self.state_path / "candidate.diff").read_text()
        self.assertIn("-" + BEFORE, diff)
        self.assertIn("+" + AFTER, diff)
        self.assertNotIn("fun added()", diff, f"{MARK} no duplicate test")

    def test_the_test_writer_sees_the_old_lines_and_the_implementation_writer_the_new_ones(self):
        self.finished(self.whole_run())
        snapshots = {stage: text for stage, _, _, text in self.providers.prompts}
        self.assertEqual((snapshots["tests"], snapshots["implement"], snapshots["final-review"]), (OLD, CHANGED, CHANGED))

    def test_a_test_the_writer_adds_runs_in_red_together_with_the_changed_one(self):
        self.providers.script = {}
        self.finished(self.whole_run())
        full = CHANGED.replace(END, END + ADDED)
        self.assertEqual(self.gates(), [("red", full), ("green", full)])

    def test_a_change_without_the_marker_is_still_made_after_red(self):
        self.providers.detail = {"test_updates": [dict(MARKED), dict(UNMARKED)]}
        self.finished(self.whole_run())
        self.assertEqual(self.gates(), [("red", CHANGED), ("green", CHANGED.replace(OTHER_BEFORE, OTHER_AFTER))],
                         f"{MARK} RED has the marked change only, GREEN has both")
        output = self.output.getvalue()
        self.assertLess(output.index("are made before RED in"), output.index("existing test lines are made in"))
        self.assertIn("RED before the fix", self.prompt("final-review"),
                      f"{MARK} the RED evidence is found although a line changed after it, as approved")

    def test_only_a_marker_in_an_assertion_message_of_the_red_file_on_the_red_route_counts(self):
        self.run_quietly(self.flow.refine)
        made = self.flow.made_before_red
        self.assertTrue(made(MARKED))
        self.assertFalse(made(UNMARKED), "no marker")
        self.assertFalse(made({**MARKED, "after": BEFORE + f"  // {RED_MARKER}"}), "the marker is in a comment")
        self.assertFalse(made({**MARKED, "path": "shop-dsl/src/test/kotlin/Other.kt"}), "RED does not run that file")
        self.flow.task["verification"] = "green"
        self.assertFalse(made(MARKED), "nothing fails first on the GREEN-only route")

    def test_the_approval_says_which_change_must_fail_before_the_fix(self):
        (self.root / PATH).write_text(OLD)
        lines = views.test_update_lines(self.root, [MARKED, UNMARKED], [MARKED])
        said = [number for number, line in enumerate(lines) if "Made before RED" in line]
        self.assertEqual(len(said), 1, lines)
        self.assertLess(said[0], lines.index(f"2. {PATH}: {UNMARKED['reason']}"), "it stands with the first change")
        self.assertNotIn("Made before RED", "\n".join(views.test_update_lines(self.root, [MARKED, UNMARKED])))


class LockedTextTest(Marked):
    def test_the_proof_is_bound_to_the_exact_test_text_that_ran_in_red(self):
        self.finished(self.whole_run())
        self.assertEqual(list(self.flow.data["red_test_text"]), [PATH])
        self.flow.require_red_tests()  # the candidate is what RED ran
        self.flow.data["edits"][PATH] = CHANGED + "// added after RED\n"
        with self.assertRaisesRegex(Blocked, f"{PATH} is not the test text that failed in RED", msg=MARK):
            self.flow.require_red_tests()

    def test_green_refuses_test_text_that_changed_after_red(self):
        self.finished(self.whole_run())
        self.flow.data["edits"][PATH] = CHANGED + "// added after RED\n"  # only added lines: the line rule lets it by
        self.flow.data["stage"] = "GREEN_VERIFICATION"
        error = self.run_quietly(self.flow.advance)
        self.assertIn("is not the test text that failed in RED", str(error), MARK)
        self.assertEqual([gate for gate, _ in self.gates()], ["red", "green"], f"{MARK} no second GREEN ran")

    def test_a_changed_approved_line_without_its_marker_text_is_refused_too(self):
        self.finished(self.whole_run())
        self.flow.data["before_updates"][PATH] = OLD.replace(END, END + ADDED)  # as if the writer's text were another
        with self.assertRaisesRegex(Blocked, "is not the test text that failed in RED", msg=MARK):
            self.flow.require_red_tests()

    def test_a_new_approved_diff_needs_a_new_red(self):
        self.finished(self.whole_run())
        again = AFTER.replace("the total", "the total after the change")
        self.providers.detail = {"test_updates": [{**MARKED, "after": again}]}
        self.providers.script = {"tests": [{"changes": []}]}
        self.run_quietly(self.flow.require_refinement)
        self.assertNotIn("red_test_text", self.flow.data, f"{MARK} a new refinement forgets the old proof")
        self.finished(self.whole_run())
        new = OLD.replace(BEFORE, again)
        self.assertEqual(self.gates(), [("red", CHANGED), ("green", CHANGED), ("red", new), ("green", new)],
                         f"{MARK} the old RED is not reused for other test text")

    def test_tests_sent_back_lose_the_proof_until_they_fail_again(self):
        self.providers.script = {"tests": [{"changes": []}, {"changes": [updates.ADDITION]}],
                                 "final-review": [{"verdict": "CHANGES_REQUIRED", "test_changes_required": True}]}
        error = self.whole_run()
        self.finished(error)
        full = CHANGED.replace(END, END + ADDED)
        self.assertEqual(self.gates(), [("red", CHANGED), ("green", CHANGED), ("red", full), ("green", full)],
                         f"{MARK} the corrected tests fail before the fix again, with the approved change made anew")


class RedGates(updates.Gates):
    """RED that first sees every test pass, as when the changed assertion shows no gap."""

    def __init__(self):
        super().__init__()
        self.red_results = [{"passed": False, "exit_code": 0, "failures": 0, "errors": 0, "skipped": 0}]

    def red(self, task, workspace, evidence):
        record = super().red(task, workspace, evidence)[0]
        return [{**record, **(self.red_results.pop(0) if self.red_results else {})}]


class RejectedRedTest(Marked):
    def test_a_red_that_is_not_accepted_returns_the_writers_own_proposal(self):
        self.quality = RedGates()
        self.providers.script = {"tests": [{"changes": []}, {"changes": [updates.ADDITION]}]}
        self.finished(self.whole_run())
        full = CHANGED.replace(END, END + ADDED)
        self.assertEqual(self.gates(), [("red", CHANGED), ("red", full), ("green", full)])
        snapshots = [text for stage, _, _, text in self.providers.prompts if stage == "tests"]
        self.assertEqual(snapshots, [OLD, OLD], f"{MARK} the writer never gets the lines the engine made")
        self.assertNotIn(AFTER.strip(), self.prompt("tests", 1).split("Correct exactly this", 1)[-1].split(
            "The owner approved", 1)[0], f"{MARK} and is not told to send them again")


SHIPPING, SHIPPING_TEST = "src/shipping.py", "tests/test_shipping.py"
SOURCE = '''FREE_FROM = 500


def shipping(subtotal, free_from=FREE_FROM):
    """NOK 79, or free from the limit."""
    return 0 if subtotal >= free_from else 79
'''
TESTS = '''import unittest

from shipping import shipping


class ShippingTest(unittest.TestCase):
    def test_the_default_limit(self):
        self.assertEqual(shipping(499), 79)
        self.assertEqual(shipping(500), 0)

    def test_a_configured_limit_is_kept(self):
        self.assertEqual(shipping(300, free_from=300), 0)
'''
LIMIT_BEFORE = "        self.assertEqual(shipping(499), 79)\n        self.assertEqual(shipping(500), 0)"
LIMIT_AFTER = (f'        self.assertEqual(shipping(500), 79, "{RED_MARKER} NOK 500 is below the new limit")\n'
               f'        self.assertEqual(shipping(600), 0, "{RED_MARKER} NOK 600 ships free")')


class ShippingModels(test_python_project.Models):
    """The default limit for free shipping moves from NOK 500 to NOK 600; the existing test of it is changed."""

    def __init__(self):
        super().__init__()
        self.fix = "FREE_FROM = 600\n"
        self.test_changes = []

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        data, stage = result.data, result.data["stage"]
        required = json.loads(schema.read_text())["required"]
        if stage == "refine":
            data["report"] = "# F001 · Free shipping from NOK 600\n\n" + "\n".join(
                f"## {heading}\n\nThe default limit is NOK 600; a configured limit still decides.\n"
                for heading in HEADINGS)
            data["refinement"].update(
                title="Free shipping from NOK 600", paths=[SHIPPING, SHIPPING_TEST], test_files=[SHIPPING_TEST],
                implementation_files=[SHIPPING], findings=["src/shipping.py:1 the limit is 500"],
                red_suite="test_shipping", pipeline="standard",
                test_updates=[{"path": SHIPPING_TEST, "before": LIMIT_BEFORE, "after": LIMIT_AFTER,
                               "reason": "The default limit for free shipping is NOK 600"}])
        elif stage == "tests":
            data["changes"] = self.test_changes
        elif stage in {"implement", "correct"}:
            data["changes"] = [{"path": SHIPPING, "before": "FREE_FROM = 500\n", "after": self.fix}]
        elif stage in {"review", "rereview"}:
            data["verdict"] = "APPROVED"
        if "findings" in required:
            data.setdefault("findings", [])
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), data, model["model"], {}, "fake-session")


class ShippingLimitTest(test_python_project.PythonProject):
    """Whole, with the real runner: the changed existing test fails on the old code and passes on the new."""

    def setUp(self):
        fixture = test_python_project.FIXTURE
        self.addCleanup(lambda: [path.unlink() for path in (fixture / SHIPPING, fixture / SHIPPING_TEST)
                                 if path.is_file()])
        super().setUp()
        (self.root / SHIPPING).write_text(SOURCE)
        (self.root / SHIPPING_TEST).write_text(TESTS)
        self.git("add", "-A")
        self.git("commit", "-qm", "shipping, free from NOK 500")
        self.models = ShippingModels()

    def run_task(self):
        self.ok("new", "feature", "Free shipping starts at NOK 600 instead of NOK 500")
        self.ok("refine", "F001")
        return self.cli("run", "F001")

    def test_the_updated_existing_test_fails_in_red_and_passes_in_green_without_a_duplicate(self):
        before = self.git("rev-parse", "HEAD")
        code, output = self.run_task()
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.models.stages.count("tests"), 1)
        self.assertIn(f"that carry {RED_MARKER} are made before RED in {SHIPPING_TEST}", output)

        red, green = self.records[0], self.records[-1]
        self.assertEqual((red["gate"], red["passed"], red["exit_code"]), ("TEST-RED", True, 1), red)
        self.assertEqual((red["tests"], red["failures"], red["errors"], red["skipped"]), (2, 1, 0, 0),
                         f"{MARK} the changed test fails, the test of a configured limit passes")
        self.assertEqual([(d["suite"], d["test"], d["type"]) for d in red["failure_details"]],
                         [("test_shipping", "ShippingTest.test_the_default_limit", "AssertionError")])
        self.assertIn(f"{RED_MARKER} NOK 500 is below the new limit", red["failure_details"][0]["message"])
        self.assertEqual(red["command"][-1], SHIPPING_TEST)
        self.assertEqual((green["gate"], green["passed"], green["exit_code"]), ("UNITTEST", True, 0), green)
        self.assertEqual(green["accepted_red"], 1, f"{MARK} the test that failed in RED ran and passed in GREEN")
        self.assertEqual(len(red["red_tests"]), 1)
        self.assertIn("RED tests that passed in this GREEN: 1", self.models.prompts["final-review"])

        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (before, ""))
        self.assertIn("Committed ", self.ok("commit", "F001"))
        self.assertEqual(sorted(self.git("diff", "--name-only", before, "verrun/F001").splitlines()),
                         [SHIPPING, SHIPPING_TEST])
        tests = self.git("show", f"verrun/F001:{SHIPPING_TEST}")
        self.assertEqual(tests + "\n", TESTS.replace(LIMIT_BEFORE, LIMIT_AFTER),
                         f"{MARK} the committed test file is the old one with the approved lines, and nothing added")
        self.assertIn("FREE_FROM = 600", self.git("show", f"verrun/F001:{SHIPPING}"))
        self.assertIn("free_from=FREE_FROM", self.git("show", f"verrun/F001:{SHIPPING}"), "the limit can still be set")

    def test_a_change_that_leaves_the_old_limit_does_not_pass_green(self):
        self.models.fix = "FREE_FROM = 500  # unchanged\n"
        code, output = self.run_task()
        self.assertNotEqual(self.state()["stage"], "COMPLETED", output)
        greens = [record for record in self.records if record["gate"] == "UNITTEST"]
        self.assertTrue(greens and not any(record["passed"] for record in greens),
                        f"{MARK} the test that failed in RED still fails\n{output}")

    def test_a_test_writer_cannot_change_the_approved_lines_or_any_other_existing_line(self):
        self.models.test_changes = [{"path": SHIPPING_TEST, "before": "        self.assertEqual(shipping(300, free_from=300), 0)",
                                     "after": f'        self.assertEqual(shipping(300, free_from=300), 79, "{RED_MARKER} x")'}]
        code, output = self.run_task()
        self.assertNotEqual(self.state()["stage"], "COMPLETED", output)
        self.assertIn("may only add lines", output, f"{MARK} an unauthorised change of a test line is refused")
        self.assertEqual(self.records, [], f"{MARK} before any check ran")


if __name__ == "__main__":
    unittest.main()
