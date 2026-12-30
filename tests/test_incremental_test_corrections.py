"""A test file the task creates keeps its proposal across test corrections, so small hunks can correct it.

Everything runs against a synthetic repository with fake providers and fake gates: no model, no Maven.
"""
from contextlib import redirect_stdout
from io import StringIO
import unittest

from test_resilience import RED_FAILURE, REVIEW, Fixture, RedGates, legacy
from verrun.core import Blocked
from verrun.intake import MAX_EDIT_CHARS, MAX_NEW_FILE_CHARS

MARK = "[F028 regression]"
NEW_PATH = legacy.TEST_PATH.replace("T.kt", "NewTest.kt")
FIXTURE_MARKER = "[F001 regression]"  # the RED marker of the synthetic task the fixture registers
DIRTY = "dirty original\n"


def assertion(number, expected="expected"):
    return f'    fun case{number}() = assertEquals("{expected}", value{number}, "{FIXTURE_MARKER} case {number}")\n'


def case(number, expected="expected"):
    return "    @Test\n" + assertion(number, expected) + "\n"


def grown(size, expected="expected"):
    """A new Kotlin test file of at least size characters."""
    body, number = "", 0
    while len(body) < size:
        body += case(number, expected)
        number += 1
    return "class NewTest {\n" + body + "}\n"


def correction(number, first):
    """A small hunk that changes the assertion of one case and adds 60 new cases after it."""
    added = "".join(case(n) for n in range(first, first + 60))
    return {"path": NEW_PATH, "before": assertion(number),
            "after": assertion(number, "corrected") + "\n" + added[:-1]}


INSERT = {"path": NEW_PATH, "before": "", "after": grown(30_000)}
HUNK_A = correction(0, 1000)
HUNK_B = correction(1, 2000)
FIRST = INSERT["after"].replace(HUNK_A["before"], HUNK_A["after"], 1)
SECOND = FIRST.replace(HUNK_B["before"], HUNK_B["after"], 1)
REPLACE = {"path": NEW_PATH, "before": "", "after": grown(20_000, "replaced")}
NO_ANCHOR = {"path": NEW_PATH, "before": "no such text\n", "after": assertion(0, "corrected")}
ADD_TO_BASELINE = {"path": legacy.TEST_PATH, "before": "    companion object {\n",
                   "after": f'    @Test\n    fun added() = assertEquals("expected", value, "{FIXTURE_MARKER} added")\n\n'
                            "    companion object {\n"}
CHANGE_BASELINE = {"path": legacy.TEST_PATH, "before": "class T {\n    companion object {\n",
                   "after": "class Changed {\n"
                            f'    @Test\n    fun changed() = assertEquals("expected", value, "{FIXTURE_MARKER} changed")\n\n'
                            "    companion object {\n"}


class SeeingGates(RedGates):
    """The scripted RED gate, which also records the production file and the new test file it was given."""

    def __init__(self, outcomes):
        super().__init__(outcomes)
        self.seen = []

    def red(self, task, workspace, evidence):
        new = workspace / NEW_PATH
        self.seen.append(((workspace / legacy.PROD_PATH).read_text(), new.read_text() if new.is_file() else None))
        return super().red(task, workspace, evidence)


class IncrementalTestCorrectionTest(Fixture):
    """A new test file's proposal stays through test corrections; a baseline test file's proposal does not."""

    def approved(self, outcomes, writes, *, final=(), test_files=(NEW_PATH,)):
        """A RED task with these test files. RED gives outcomes in order and then passes. The test writer sends
        writes[n] on its call n and the last of them after that; each final review takes the next (verdict,
        test changes required) from final."""
        self.providers.detail.update(test_files=list(test_files), red_suite="NewTest")
        self.gates = self.base.gates = SeeingGates(outcomes)
        original, writes, final = self.providers.invoke, list(writes), list(final)
        self.snapshots = []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            if stage == "tests":
                new = cwd / NEW_PATH
                self.snapshots.append(new.read_text() if new.is_file() else None)
                data["changes"] = [dict(change) for change in writes[min(len(self.snapshots), len(writes)) - 1]]
            elif stage == "final-review" and final:
                data["verdict"], required = final.pop(0)
                if data["verdict"] != "APPROVED":
                    data["report"] = REVIEW
                if "test_changes_required" in data:
                    data["test_changes_required"] = required
            return result

        self.providers.invoke = invoke
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def drive(self, flow, stop=None):
        """Advance the task; the stop it ends with, or None."""
        try:
            with redirect_stdout(StringIO()):
                flow.advance(stop=stop)
        except Blocked as error:
            return error
        return None

    def snapshot(self, call):
        """The new test file as the test writer saw it on its call (from 0), or None."""
        return self.snapshots[call] if call < len(self.snapshots) else None

    def prompt_of_tests(self, call):
        prompts = [prompt for prompt in self.providers.inputs if " · tests · " in prompt.splitlines()[0]]
        return prompts[call] if call < len(prompts) else ""

    def first_red_failed(self, flow):
        """Write the new test file, let RED fail once and stop where the tests return to their writer."""
        self.assertIsNone(self.drive(flow, "RED_VERIFICATION"), f"{MARK} the first test proposal is applied")
        self.assertIsNone(self.drive(flow, "TEST_IMPLEMENTATION"), f"{MARK} RED returns the tests to their writer")
        self.assertEqual(flow.data["stage"], "TEST_IMPLEMENTATION", f"{MARK} a test correction is due")

    def test_a_new_test_file_grows_past_the_new_file_limit_through_small_hunks(self):
        self.assertLessEqual(len(INSERT["after"]), MAX_NEW_FILE_CHARS, f"{MARK} the first insertion fits")
        self.assertLessEqual(len(HUNK_A["before"]) + len(HUNK_A["after"]), MAX_EDIT_CHARS, f"{MARK} a small hunk")
        flow = self.approved([RED_FAILURE], [[INSERT], [HUNK_A]])
        self.first_red_failed(flow)
        self.assertEqual(flow.data["edits"].get(NEW_PATH), INSERT["after"],
                         f"{MARK} the proposal of a new test file is kept")
        error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the hunk is accepted and RED passes: {error}")
        self.assertEqual(self.snapshot(1), INSERT["after"], f"{MARK} the correction sees the kept proposal")
        self.assertIn("Your earlier version of these new test files is in the snapshot", self.prompt_of_tests(1),
                      f"{MARK} and is told so")
        self.assertNotIn("are no longer in the snapshot", self.prompt_of_tests(1), f"{MARK} nothing was dropped")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), FIRST, f"{MARK} the hunk applies to the kept proposal")
        self.assertGreater(len(flow.data["edits"].get(NEW_PATH, "")), MAX_NEW_FILE_CHARS,
                           f"{MARK} the file grows past the new-file limit")
        self.assertEqual(self.gates.seen[-1], (DIRTY, FIRST), f"{MARK} RED runs the grown file without production")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION", f"{MARK} the task goes on to the implementation")

    def test_two_corrections_in_a_row_each_build_on_the_kept_proposal(self):
        flow = self.approved([RED_FAILURE, RED_FAILURE], [[INSERT], [HUNK_A], [HUNK_B]])
        error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} both corrections are accepted: {error}")
        self.assertEqual(self.snapshot(1), INSERT["after"], f"{MARK} the first correction sees the first proposal")
        self.assertEqual(self.snapshot(2), FIRST, f"{MARK} the second correction sees the first correction")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), SECOND, f"{MARK} the second hunk builds on the first")
        self.assertEqual(self.gates.seen[-1], (DIRTY, SECOND), f"{MARK} RED runs the twice corrected file")
        self.assertEqual(flow.data.get("red_corrections"), 2, f"{MARK} two test corrections were used")

    def test_a_refused_correction_leaves_the_kept_proposal_byte_identical(self):
        flow = self.approved([RED_FAILURE], [[INSERT], [NO_ANCHOR], [HUNK_A]])
        self.first_red_failed(flow)
        kept = flow.data["edits"].get(NEW_PATH, "").encode()
        self.assertEqual(kept, INSERT["after"].encode(), f"{MARK} the proposal of a new test file is kept")
        error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the correction after the refused one is accepted: {error}")
        self.assertIn(f"Expected one exact anchor in {NEW_PATH}", self.prompt_of_tests(2),
                      f"{MARK} the hunk without an anchor is refused against the kept proposal")
        self.assertEqual((self.snapshot(2) or "").encode(), kept,
                         f"{MARK} the refused correction leaves the kept proposal byte-identical")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), FIRST, f"{MARK} the next hunk applies to it")

    def test_the_kept_proposal_survives_an_interruption_and_the_next_hunk_applies_after_resume(self):
        flow = self.approved([RED_FAILURE, RED_FAILURE], [[INSERT], [HUNK_A], [HUNK_B]])
        self.first_red_failed(flow)
        error = self.drive(flow, "RED_VERIFICATION")
        self.assertIsNone(error, f"{MARK} the first correction is applied before the interruption: {error}")
        resumed = self.base.flow(flow.task["id"])
        self.assertEqual(resumed.data["stage"], "RED_VERIFICATION", f"{MARK} the saved state resumes at RED")
        self.assertEqual(resumed.data["edits"].get(NEW_PATH), FIRST, f"{MARK} the saved state holds the correction")
        error = self.drive(resumed, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the next correction after the resume is accepted: {error}")
        self.assertEqual(self.snapshot(2), FIRST, f"{MARK} the writer sees the kept proposal after the resume")
        self.assertEqual(resumed.data["edits"].get(NEW_PATH), SECOND, f"{MARK} the next hunk applies after resume")
        self.assertEqual(self.state()["edits"].get(NEW_PATH), SECOND, f"{MARK} the saved state keeps it")

    def test_one_insertion_with_an_empty_before_still_replaces_a_kept_new_file(self):
        """Passes on the baseline by design: a full replacement works today and must keep working."""
        self.assertGreater(len(REPLACE["after"]), MAX_EDIT_CHARS, f"{MARK} larger than an edit of an existing file")
        self.assertLessEqual(len(REPLACE["after"]), MAX_NEW_FILE_CHARS, f"{MARK} within the new-file limit")
        flow = self.approved([RED_FAILURE], [[INSERT], [REPLACE]])
        error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the replacement is accepted: {error}")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), REPLACE["after"], f"{MARK} the insertion replaces the file")
        self.assertEqual(self.gates.seen[-1], (DIRTY, REPLACE["after"]), f"{MARK} RED runs the replacement")

    def test_return_to_red_keeps_the_failed_test_under_its_name(self):
        flow = self.approved([RED_FAILURE], [[INSERT, ADD_TO_BASELINE]],
                             test_files=(legacy.TEST_PATH, NEW_PATH))
        self.assertIsNone(self.drive(flow, "RED_VERIFICATION"))
        flow.tests_back("Correct the boundary case", "Review returned the tests")
        reason = flow.data["correction_reason"]
        self.assertIn("A test that failed before the fix stays under its name", reason)
        self.assertNotIn("left out", reason)

    def test_a_baseline_test_file_drops_its_proposal_and_keeps_its_baseline_lines(self):
        """Passes on the baseline by design: a test file in the approved baseline works as today."""
        flow = self.approved([RED_FAILURE], [[INSERT, ADD_TO_BASELINE], [CHANGE_BASELINE]],
                             test_files=(legacy.TEST_PATH, NEW_PATH))
        self.first_red_failed(flow)
        self.assertNotIn(legacy.TEST_PATH, flow.data["edits"], f"{MARK} the baseline test file's proposal is dropped")
        error = self.drive(flow, "RED_VERIFICATION")
        self.assertIsInstance(error, Blocked, f"{MARK} a change of a baseline line is never accepted")
        self.assertIn("Test-first proposals may only add lines to existing test files", self.prompt_of_tests(2),
                      f"{MARK} the change of a baseline line is refused")
        self.assertNotIn("class Changed", flow.data["edits"].get(legacy.TEST_PATH, ""),
                         f"{MARK} the baseline lines stay protected")

    def test_the_writer_is_told_about_dropped_additions_until_they_are_back(self):
        flow = self.approved([RED_FAILURE, RED_FAILURE], [[INSERT, ADD_TO_BASELINE], [HUNK_A], [HUNK_B, ADD_TO_BASELINE]],
                             test_files=(legacy.TEST_PATH, NEW_PATH))
        error = self.drive(flow, "IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the third proposal passes: {error}")
        self.assertNotIn("are no longer in the snapshot", self.prompt_of_tests(0), f"{MARK} nothing was dropped yet")
        for call in (1, 2):
            prompt = self.prompt_of_tests(call)
            self.assertIn("are no longer in the snapshot", prompt, f"{MARK} correction {call} names the loss")
            self.assertIn("fun added()", prompt, f"{MARK} correction {call} shows what was dropped")
        self.assertIn("fun added()", flow.data["edits"].get(legacy.TEST_PATH, ""), f"{MARK} the addition is back")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), SECOND, f"{MARK} beside the corrected new file")
        self.assertNotIn("dropped_tests", flow.data, f"{MARK} nothing is missing any longer")

    def test_a_new_baseline_or_refinement_forgets_dropped_additions(self):
        for start in ("baseline", "refinement"):
            with self.subTest(start):
                self.setUp()
                flow = self.approved([RED_FAILURE], [[INSERT, ADD_TO_BASELINE]], test_files=(legacy.TEST_PATH, NEW_PATH))
                self.first_red_failed(flow)
                self.assertIn(legacy.TEST_PATH, flow.data["dropped_tests"], f"{MARK} fixture: additions were dropped")
                if start == "refinement":
                    flow.require_refinement()
                else:
                    (self.root / "README.md").write_text("Unrelated documentation change\n")
                    with redirect_stdout(StringIO()):
                        with self.assertRaisesRegex(Blocked, "drifted"):
                            flow.prepare()
                        self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
                self.assertNotIn("dropped_tests", flow.data, f"{MARK} a discarded plan's tests are not asked for")

    def test_on_the_red_route_only_production_changes_are_set_aside_and_wait_unchanged(self):
        flow = self.approved([], [[INSERT], [HUNK_A]], final=[("CHANGES_REQUIRED", True), ("APPROVED", False)])
        error = self.drive(flow, "FINAL_REVIEW")
        self.assertIsNone(error, f"{MARK} the task reaches the final review: {error}")
        error = self.drive(flow, "TEST_IMPLEMENTATION")
        self.assertIsNone(error, f"{MARK} the final review returns the tests to their writer: {error}")
        self.assertEqual(flow.data.get("set_aside"), {legacy.PROD_PATH: "implemented\n"},
                         f"{MARK} the production changes are set aside")
        self.assertNotIn(NEW_PATH, flow.data.get("set_aside", {}), f"{MARK} the new test file is not set aside")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), INSERT["after"],
                         f"{MARK} the new test file's proposal stays in the edits")
        self.assertNotIn(legacy.PROD_PATH, flow.data["edits"], f"{MARK} the production changes leave the edits")
        error = self.drive(flow, "FINAL_APPROVAL_REQUIRED")
        self.assertIsNone(error, f"{MARK} the corrected tests fail again and the task goes on: {error}")
        self.assertEqual(self.snapshot(1), INSERT["after"], f"{MARK} the correction sees the kept proposal")
        self.assertEqual(self.gates.seen[-1], (DIRTY, FIRST),
                         f"{MARK} the corrected tests run without the production changes")
        self.assertEqual(flow.data["edits"].get(NEW_PATH), FIRST, f"{MARK} the hunk applies to the kept proposal")
        self.assertEqual(flow.data["edits"].get(legacy.PROD_PATH), "implemented\n",
                         f"{MARK} the production changes return unchanged")
        self.assertNotIn("set_aside", flow.data, f"{MARK} nothing waits any longer")
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")


if __name__ == "__main__":
    unittest.main()
