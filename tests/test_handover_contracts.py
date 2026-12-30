"""What a prompt must say so that work already done is not lost on the way: the proposed tests and the test strategy.

State and prompts come from the engine's own steps and prompt builder. The fake writer does exactly what its prompt
says and no more, so a test it leaves out is one the prompt let it leave out. No model, network or build is used.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_prompts
import test_verrun as legacy
from test_mixed_findings import MixedFixture, mixed
from test_rereview_context import CART, TESTER, RereviewFixture
from verrun.intake import apply_edit_contract
from verrun.workflow_context import CONTEXT_LEVEL, EARLIER_INSTRUCTION, PROMPT_CONTEXT, REREVIEW_EARLIER
from verrun.workflow_implementation import write_tests

OLD, PROD = test_prompts.TEST_FILE, test_prompts.PROD_FILE
NEW = OLD.replace("PathTest", "NewPathTest")
ANCHOR = "    companion object {\n"
FINDING = "The final review requires test changes.\n\nBlocking findings:\n- PathTest.kt lacks a case for dots"
DIFF = r"(?:(?:---|\+\+\+|@@|[ +-]).*(?:\n|$))+"


def case(name, task="F900"):
    return f'    @Test\n    fun {name}() = assertEquals("expected", value, "[{task} regression] {name}")\n\n'


def existing(*names):
    return "class PathTest {\n" + "".join(map(case, names)) + ANCHOR + "    }\n}\n"


def created(*names):
    return "class NewPathTest {\n" + "".join(map(case, names)) + "}\n"


def names(text):
    return re.findall(r"fun (\w+)\(\)", text or "")


def asked_again(prompt, text, unwanted=None):
    """The tests the prompt tells the writer to send again, given the file as the writer sees it.

    unwanted: a test the correction asks to replace. It is left out only where the prompt allows that."""
    wanted = []
    for lead, diff in re.findall(rf"^([^\n]*\b[Ss]end\b[^\n]*\bagain\b[^\n]*):\n({DIFF})", prompt, re.M):
        wanted += [name for name in re.findall(r"^\+    fun (\w+)\(\)", diff, re.M)
                   if ("missing from the snapshot" not in lead or name not in names(text))
                   and not (name == unwanted and "left out only where this correction requires it" in lead)]
    return list(dict.fromkeys(wanted))


def about_the_report(prompt):
    """The sentences of the rereview instruction that say what the report holds."""
    text = prompt.split(f"{EARLIER_INSTRUCTION}:\n", 1)[1].split("\n\n", 1)[0]
    return [sentence for sentence in re.split(r"(?<=\.)\s", text) if "the report" in sentence]


class Asked(Exception):
    """The prompt is known; the writer gives no answer."""


class TestsGoBackTest(test_prompts.PromptFixture):
    """The real return of the tests, then the real step and prompt of their writer. No Git, so each case is cheap."""

    def returned(self, verification, edits, **options):
        (self.root / ".verrun/local/F900/state.json").unlink(missing_ok=True)  # each case starts from its own state
        flow = self.flow("fast", test_prompts.refinement(verification=verification, test_files=[OLD, NEW]))
        flow.cfg["verrun"]["max_correction_iterations"] = 2
        (self.root / OLD).parent.mkdir(parents=True, exist_ok=True)
        (self.root / OLD).write_text(existing())
        flow.data.update(stage="FINAL_REVIEW", edits=dict(edits), baseline={
            "fingerprint": "f" * 64, "manifest": {OLD: {"kind": "F"}, PROD: {"kind": "F"}}})
        with redirect_stdout(StringIO()):
            flow.tests_back(FINDING, "Test correction 1/2", **options)
        return flow

    def prompt(self, flow):
        def invoke(stage, role, allowed, context, **options):
            raise Asked(flow.compact_prompt(stage, role, {}, allowed, dict(context)))

        flow.invoke = invoke
        with self.assertRaises(Asked) as asked, redirect_stdout(StringIO()):
            write_tests(flow)
        return str(asked.exception)

    def answer(self, flow, *changes):
        """The writer's edits through the real edit contract and test rules."""
        changes = [dict(zip(("path", "before", "after"), change)) for change in changes]
        flow.apply({"changes": apply_edit_contract(self.root, flow.edited_by(changes), changes,
                                                   flow.task["test_files"], cfg=flow.cfg)}, tests=True)

    def test_the_writer_is_told_to_send_again_what_left_an_existing_file(self):
        for verification in ("red", "green", "preserve"):
            with self.subTest(verification=verification):
                flow = self.returned(verification, {OLD: existing("spaces", "slashes"), PROD: "fixed\n"})
                self.assertNotIn(OLD, flow.data["edits"], "the additions have left the snapshot")
                self.assertEqual(asked_again(self.prompt(flow), existing()), ["spaces", "slashes"])

    def test_a_test_the_correction_replaces_is_the_only_one_left_out(self):
        prompt = self.prompt(self.returned("green", {OLD: existing("spaces", "slashes")}))
        self.assertEqual(asked_again(prompt, existing(), unwanted="slashes"), ["spaces"])

    def test_a_new_test_file_stays_and_is_never_asked_for_again(self):
        flow = self.returned("green", {OLD: existing("spaces"), NEW: created("tabs", "quotes")})
        self.assertEqual(names(flow.data["edits"][NEW]), ["tabs", "quotes"], "the new file is still in the snapshot")
        prompt = self.prompt(flow)
        self.assertIn(f"replaces the whole file:\n{NEW}", prompt)
        self.assertEqual(asked_again(prompt, existing()), ["spaces"], "only what left the snapshot is asked for")
        self.answer(flow, (NEW, case("tabs"), case("tabs") + case("dots")))
        self.assertEqual(names(flow.data["edits"][NEW]), ["tabs", "dots", "quotes"], "a small edit keeps the rest")

    def test_additions_that_stay_in_the_snapshot_are_not_asked_for(self):
        # A counterexample: after a syntax error in a new test on the GREEN route nothing leaves the snapshot.
        flow = self.returned("green", {OLD: existing("spaces")}, syntax_only=True)
        self.assertEqual(names(flow.data["edits"][OLD]), ["spaces"])
        self.assertEqual(asked_again(self.prompt(flow), flow.data["edits"][OLD]), [])

    def test_after_a_refused_correction_only_what_is_missing_is_asked_for(self):
        # On the GREEN route a refused proposal can already be in the snapshot; on the RED route it never is.
        for verification, again in (("green", []), ("red", ["spaces", "slashes", "dots"])):
            with self.subTest(verification=verification):
                flow = self.returned(verification, {OLD: existing("spaces", "slashes")})
                self.answer(flow, (OLD, ANCHOR, case("spaces") + case("slashes") + case("dots") + ANCHOR))
                with redirect_stdout(StringIO()):
                    flow.retry_tests("Create the missing test files promised in the approved plan: X.kt.")
                text = flow.data["edits"].get(OLD, existing())
                self.assertEqual(asked_again(self.prompt(flow), text), again)

    def test_the_text_of_a_test_left_out_is_still_there_when_red_asks_for_it(self):
        flow = self.returned("red", {OLD: existing("spaces", "slashes")})
        self.answer(flow, (OLD, ANCHOR, case("spaces") + ANCHOR))
        with redirect_stdout(StringIO()):
            flow.retry_tests("Tests that failed in the accepted RED are missing: PathTest.slashes.")
        self.assertIn("slashes", asked_again(self.prompt(flow), existing()))


class NoTestIsLostTest(MixedFixture):
    """Whole runs with final reviews that ask for one more test each."""

    def run_with(self, *findings, green):
        original, red, self.asked = self.providers.invoke, self.gates.red, []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "tests":
                text = (cwd / legacy.TEST_PATH).read_text()
                wanted = [*asked_again(prompt, text), *re.findall(r"lacks a case for (\w+)", prompt)]
                self.asked.append(wanted)
                result.data["changes"] = [{"path": legacy.TEST_PATH, "before": ANCHOR, "after": "".join(
                    case(name, "F001") for name in wanted or ["spaces", "slashes"]) + ANCHOR}]
            return result

        def named(task, workspace, evidence):
            records = red(task, workspace, evidence)
            records[-1]["red_tests"] = [{"module": "shop", "suite": "T", "class": "T", "name": name} for name in names(
                (workspace / legacy.TEST_PATH).read_text()) if name != "spaces"]  # it passes before the fix as well
            return records

        self.providers.invoke, self.gates.red = invoke, named
        reviews = [mixed(f"T.kt lacks a case for {name}")[0] for name in findings] + [mixed()[1]]
        flow = self.start(reviews, green=green)
        _, error = self.drive(flow)
        self.assertIsNone(error)
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        return names(flow.data["edits"][legacy.TEST_PATH])

    def test_a_later_correction_keeps_the_test_that_closed_an_earlier_finding(self):
        self.assertEqual(self.run_with("dots", "tabs", green=True), ["spaces", "slashes", "dots", "tabs"])
        self.assertEqual(self.asked[1:], [["spaces", "slashes", "dots"], ["spaces", "slashes", "dots", "tabs"]])

    def test_the_red_route_keeps_a_test_that_passed_before_the_fix_and_needs_no_extra_call(self):
        # RED asks for a lost test that had failed. One that guards behavior that stays has only the prompt.
        self.assertEqual(self.run_with("dots", green=False), ["spaces", "slashes", "dots"])
        self.assertEqual(len(self.asked), 2)


STRATEGY = "".join(f"- AC-{number:02}: {NEW} case{number}, expected {number}; boundary {number - 1}.\n"
                   for number in range(1, 13))


class StrategyFollowsThePlanTest(test_prompts.PromptFixture):
    """The tester's report on the revised plan is all the test writer gets of the strategy."""

    def rereview(self, role, findings):
        """The real prompt of a rereview, after a round in which the role gave these blocking findings."""
        flow = self.flow("standard", test_prompts.refinement(test_files=[OLD, NEW]), plan=True)
        flow.data.update({PROMPT_CONTEXT: CONTEXT_LEVEL, "agents": flow.read_agents(), "baseline": {
            "fingerprint": "f" * 64, "manifest": {OLD: {"kind": "F"}, PROD: {"kind": "F"}}}})
        reviews = {name: {"artifact": flow.artifact(f"{name}.md", STRATEGY), "findings": [
            {"text": text, "severity": "blocking"} for text in findings if name == role]}
            for name in ("architect", "tester")}
        flow.data[REREVIEW_EARLIER] = flow.previous_review_inputs(reviews)
        flow.data["plan"] = flow.artifact("plan-2.md", f"# Plan 2\n\nAdd {NEW}.\n")
        return flow.compact_prompt("rereview", role, {}, (), flow.review_context("rereview", role))

    def test_no_sentence_limits_the_report_to_what_is_still_open(self):
        for findings in (["No planned test shows AC-08."], []):  # its finding is closed, or it never had one
            with self.subTest(findings=findings):
                prompt = self.rereview("tester", findings)
                self.assertIn("return a complete strategy for the revised plan", prompt)
                for sentence in about_the_report(prompt):
                    self.assertIn("an earlier finding", sentence, "the limit is about earlier findings, not the report")

    def test_every_reviewer_still_explains_an_open_finding_in_the_report(self):
        # The planner gets the report and the text of an open finding, but not the evidence in previous_findings.
        for role in ("architect", "tester"):
            with self.subTest(role=role):
                said = about_the_report(self.rereview(role, ["Name the helper in step 2."]))
                self.assertEqual(len(said), 1, said)
                self.assertRegex(said[0], r"explain .*still open")


class StrategyReachesTheWriterTest(RereviewFixture):
    def test_the_test_writer_gets_the_whole_strategy_after_the_finding_is_closed(self):
        original, sent = self.providers.invoke, []

        def invoke(role, model, prompt, cwd, schema):
            result, stage = original(role, model, prompt, cwd, schema), prompt.split(" · ")[1]
            if (stage, role) == ("rereview", "tester"):
                limited = any("an earlier finding" not in sentence for sentence in about_the_report(prompt))
                result.data["report"] = "Nothing is still open.\n" if limited else STRATEGY
            elif stage == "tests":
                sent.append(prompt)
            return result

        self.providers.invoke = invoke
        self.ready(self.run_plan({TESTER: [("CHANGES_REQUIRED", "Plan a case for AC-08.\n", [CART])]}))
        with redirect_stdout(StringIO()):
            self.flow.approve("plan", self.confirm)
            self.flow.advance("RED_VERIFICATION")
        self.assertIn(f"Independent test strategy:\n{STRATEGY.strip()}", sent[0])


if __name__ == "__main__":
    unittest.main()
