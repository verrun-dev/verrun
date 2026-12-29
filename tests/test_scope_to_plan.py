"""A Fast task that needs existing test lines changed starts again with a plan, and only the owner can say so.

The real command line runs with fake models. The first class has fake builds. The last one runs real Python
builds of a small shop, where the same question has two right answers: the price was changed on purpose, or the
change is wrong and the older test is right.
"""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_python_project as python_project
import test_verrun as legacy
from test_auto_run import AutoRun, NEW
from verrun import main, scope_requests, scope_to_plan
from verrun.core import Blocked
from verrun.rules import OWNER

OLD = legacy.TEST_PATH.replace("T.kt", "Old.kt")
LINE = '    fun price() = assertEquals(30, price("coffee"))'
OLD_TEXT = f"class Old {{\n    @Test\n{LINE}\n}}\n"
ENTRY = {"operation": "update_existing_test", "path": OLD, "reason": "The older test expects yesterday's price"}
UPDATE = {"path": OLD, "before": LINE, "after": LINE.replace("30", "35"), "phase": "before_green",
          "reason": "The approved price makes this line wrong"}
FAST = ["refine", "tests", "implement"]
PLANNED = ["plan", "review", "review", "tests", "implement", "final-review"]


class FastTaskTest(AutoRun):
    """asks: the stage whose model asks once for a change of the old line, in a file outside the approved scope."""

    asks, entries = "implement", [ENTRY]

    def setUp(self):
        super().setUp()
        (self.root / OLD).write_text(OLD_TEXT)
        self.git("add", OLD)
        self.git("commit", "-qm", "an older test")
        self.terminal, self.replies, self.prompts, sent = True, ["y\n"], {}, []
        original, ask = self.providers.invoke, main.confirm_scope

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            stage = result.data["stage"]
            self.prompts.setdefault(stage, []).append(prompt)
            if stage == self.asks and not sent:
                sent.append(stage)
                result.data.update(verdict="SCOPE_REQUIRED", scope_request=self.entries, test_updates=[UPDATE],
                                   changes=[])
            return result

        def confirm(question):
            self.look = self.replies.pop(0) if self.replies else "\n"  # after that the owner only presses Enter
            if isinstance(self.look, BaseException):
                raise self.look
            return ask(question)

        self.providers.invoke = invoke
        patcher = patch.object(main, "confirm_scope", side_effect=confirm)
        patcher.start()
        self.addCleanup(patcher.stop)

    def unattended(self):
        """Run until the request with nobody at the terminal. The owner is there from then on."""
        self.terminal = False
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (main.STOPPED, "PAUSED"), output)
        self.assertEqual((self.questions, self.stages()), ([], FAST))
        self.terminal = True
        return output

    def test_one_yes_takes_the_task_through_a_plan_to_a_local_commit(self):
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages(), FAST + PLANNED)
        self.assertEqual(self.gates.calls, ["red", "red", "green"], "no earlier build result is used again")
        self.assertEqual(len(self.questions), 1, self.questions)
        state = self.state()
        self.assertEqual((state["stage"], state["pipeline"]), ("COMPLETED", "standard"))
        for kind in ("baseline", "plan", "final"):
            binding = state["approvals"][kind]["binding"]
            self.assertEqual((binding["pipeline"], binding["scope"]["test_updates"]), ("standard", [UPDATE]), kind)
        self.assertEqual(state["approvals"]["baseline"]["actor"], OWNER)
        self.assertNotIn("active", state["timing"])
        self.assertEqual(self.git("show", f"verrun/F001:{OLD}") + "\n", OLD_TEXT.replace("30", "35"))

    def test_the_question_says_what_changes_what_is_dropped_and_what_it_costs(self):
        self.replies = []
        self.auto(*NEW)
        self.assertTrue(self.questions, "the owner is asked")
        question = self.questions[0]
        for text in ("-" + LINE, "+" + LINE.replace("30", "35"), "before_green", UPDATE["reason"], ENTRY["reason"],
                     "Fix path encoding", "fast → standard", "reviews by separate providers",
                     f"Dropped     {legacy.TEST_PATH}", ".verrun/local/F001/history",
                     "3 used, 6 new (plan 1, review 2, tests 1, implement 1, final-review 1), 9 in all"):
            self.assertIn(text, question)
        self.assertRegex(question, r"The limit is \d+\.\n")
        self.assertTrue(question.endswith("[y/N] "), question)

    def test_only_a_build_can_say_that_the_old_lines_fail(self):
        self.unattended()
        flow = self.flow()
        fresh = scope_to_plan.proposal(flow, scope_requests.verify(flow, flow.data["pending_scope"]))
        failed = "Failed test: Old · price (failure AssertionError): 35 != 30"
        for reason, build in ((None, False), (f"The final review requires changes.\n\n{failed}", False),
                              (f"Quality checks failed: UNITTEST.\n{failed}\nThe owner keeps the lines", True)):
            with self.subTest(reason=reason):
                flow.data["correction_reason"] = reason
                question = scope_to_plan.question(flow, fresh, [])
                self.assertEqual((failed in question, "No build has shown" in question), (build, not build))
                self.assertNotIn("More tests failed", question)
        flow.data["correction_reason"] = "\n".join(["Quality checks failed: UNITTEST.", *[failed] * 6])
        question = scope_to_plan.question(flow, fresh, [])
        self.assertEqual((question.count(failed), "More tests failed" in question), (5, True), "never cut in silence")

    def test_without_a_yes_nothing_changes_and_the_question_can_be_answered_later(self):
        output = self.unattended()
        self.assertIn("approve F001", output)
        saved = self.task_files()
        self.terminal = False
        self.assertEqual((self.cli("approve", "F001")[0], self.questions), (1, []), "nobody is there to ask")
        self.terminal = True
        for reply in ("n\n", "\n", "", "maybe\n"):
            with self.subTest(reply=reply):
                self.replies = [reply, reply]
                self.assertEqual(self.cli("approve", "F001")[0], 1)
                self.assertEqual(self.task_files(), saved)
        self.assertEqual(self.auto("resume", "F001", "--auto")[0], main.STOPPED)
        self.assertEqual((self.stages(), self.state()["pipeline"]), (FAST, "fast"))

    def test_an_interrupted_question_and_a_stop_after_the_yes_continue_from_what_was_saved(self):
        self.unattended()
        self.replies = [KeyboardInterrupt()]
        self.assertNotEqual(self.cli("approve", "F001")[0], 0)
        self.assertEqual((self.state()["stage"], self.state()["pipeline"]), ("PAUSED", "fast"))
        self.replies = ["y\n"]
        self.assertIn("resume F001 --auto", self.ok("approve", "F001"))
        self.assertEqual((self.stages(), self.state()["resume_stage"]), (FAST, "REFINED"), "a yes starts no call here")
        self.providers.failures.append(("plan", "codex", "quota"))
        self.assertEqual(self.auto("resume", "F001", "--auto")[0], main.STOPPED)
        self.assertFalse(self.committed())
        self.ok("resume", "F001", "--auto")
        self.assertEqual(self.stages(), FAST + ["plan"] + PLANNED)
        self.assertTrue(self.committed())
        self.assertEqual(len(self.state()["scope_extensions"]), 1)

    def test_nothing_from_the_earlier_attempt_is_valid_after_the_yes(self):
        self.unattended()
        before = self.state()
        self.ok("approve", "F001")
        state = self.state()
        old = json.loads((self.root / ".verrun/local/F001" / state["scope_extensions"][0]["archive"]).read_text())
        for key in ("pipeline", "edits", "gates", "approvals", "refinement", "pending_scope"):
            self.assertEqual(old[key], before[key], f"{key} is kept in the archive")
        self.assertEqual((state["edits"], state["gates"], state["reviews"], list(state["approvals"])),
                         ({}, [], {}, ["baseline"]))
        self.assertEqual(state["runs"], before["runs"], "used calls stay on record")
        self.assertIn(state["scope_extensions"][0]["archive"], state["events"][-1]["note"])
        flow = self.flow()
        self.assertTrue(flow.has_approval("baseline"))
        flow.data["approvals"] = old["approvals"]
        self.assertFalse(flow.has_approval("baseline"), "the approval of the Fast scope")

    def test_used_calls_count_towards_the_typed_limit_and_a_typed_route_is_left_only_by_the_question(self):
        self.terminal = False
        self.ok(*NEW[:3])
        self.ok("refine", "F001", "--pipeline", "fast")
        self.terminal = True
        code, output = self.auto("run", "F001", "--pipeline", "fast", "--auto", "--max-calls", "6")
        self.assertEqual((code, len(self.questions)), (main.STOPPED, 1), output)
        self.assertIn("fast → standard", self.questions[0])
        self.assertIn("The limit is 6, too low for all of them", self.questions[0])
        self.assertIn("Model call limit reached", output)
        self.assertEqual(self.stages(), FAST + PLANNED[:3])
        with self.assertRaisesRegex(Blocked, "Pipeline is pinned to the task"):
            self.cli("run", "F001", "--auto", "--pipeline", "fast")
        self.ok("resume", "F001", "--auto", "--max-calls", "9")
        self.assertEqual(self.stages(), FAST + PLANNED, "exactly the calls the question named")
        self.assertTrue(self.committed())

    def test_more_files_and_old_lines_are_one_question_with_the_changelog(self):
        for name in ("README.md", "CHANGELOG.md"):
            (self.root / name).write_text("# Project\n")
        self.git("add", "README.md", "CHANGELOG.md")
        self.git("commit", "-qm", "documents")
        self.providers.detail.update(implementation_files=["README.md"])
        self.providers.after_tests = lambda: self.providers.detail.update(implementation_files=[legacy.PROD_PATH])
        self.entries = [{"operation": "modify_file", "path": legacy.PROD_PATH, "reason": "Fix the encoder"}, ENTRY]
        code, output = self.auto(*NEW)
        self.assertEqual((code, len(self.questions)), (0, 1), output)
        for text in (f"modify_file  {legacy.PROD_PATH}", "modify_file  CHANGELOG.md", "-" + LINE):
            self.assertIn(text, self.questions[0])
        scope = self.state()["approvals"]["final"]["binding"]["scope"]
        self.assertEqual(scope["implementation_files"], ["README.md", legacy.PROD_PATH, "CHANGELOG.md"])
        self.assertEqual((scope["automatic_changelog"], scope["test_updates"]), (True, [UPDATE]))

    def test_the_plan_reviews_can_still_stop_lines_the_owner_said_yes_to(self):
        invoke = self.providers.invoke

        def refuse(role, model, prompt, cwd, schema):
            result = invoke(role, model, prompt, cwd, schema)
            if result.data["stage"] in {"review", "rereview"}:
                result.data["verdict"] = "CHANGES_REQUIRED"
            return result

        self.providers.invoke = refuse
        self.assertNotEqual(self.auto(*NEW)[0], 0)
        self.assertEqual((self.stages()[:6], self.state()["pipeline"]), (FAST + PLANNED[:3], "standard"))
        self.assertNotIn("plan", self.state()["approvals"])
        self.assertEqual((self.stages().count("tests"), self.committed()), (1, False), "only the Fast attempt wrote")

    def test_a_reviewer_can_ask_after_a_passing_build_and_that_result_is_dropped_too(self):
        self.asks = "final-review"
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages(), [*FAST, "final-review", *PLANNED])
        self.assertEqual(self.gates.calls, ["red", "green"] * 2)
        self.assertTrue(self.committed())

    def test_the_owner_can_keep_the_old_lines_and_have_the_change_corrected(self):
        self.replies = ["n\n", "y\n"]
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (main.STOPPED, "PAUSED"), output)
        self.assertEqual(self.stages(), FAST, "no call starts before the owner resumes")
        self.assertIn("resume F001 --auto", output)
        self.ok("resume", "F001", "--auto")
        self.assertEqual(self.stages(), [*FAST, "correct", "final-review"])
        self.assertIn(f"The owner keeps the existing lines of {OLD}", self.prompts["correct"][0])
        state = self.state()
        self.assertEqual((state["pipeline"], state["approvals"]["baseline"]["binding"]["pipeline"]), ("fast", "fast"))
        self.assertNotIn(OLD, state["edits"])
        self.assertEqual(len(state["autonomy"]["person_correction"]), 1)
        self.assertTrue(self.committed())

    def test_an_owner_who_keeps_the_old_lines_with_approve_is_told_how_to_go_on(self):
        self.unattended()
        self.replies = ["n\n", "y\n"]
        code, output = self.cli("approve", "F001")
        self.assertEqual((code, self.stages()), (1, FAST), "nothing is approved and no call starts")
        self.assertIn("Existing test lines kept. With ./verrun resume F001 --auto, the writer of the change", output)
        self.assertNotIn("pending_scope", self.state())

    def test_the_test_writer_is_told_that_the_old_lines_stay(self):
        self.asks, self.replies = "tests", ["n\n", "y\n"]
        self.assertEqual(self.auto(*NEW)[0], main.STOPPED)
        self.ok("resume", "F001", "--auto")
        self.assertEqual(self.stages(), ["refine", "tests", "tests", "implement", "final-review"])
        self.assertIn(f"The owner keeps the existing lines of {OLD}", self.prompts["tests"][1])
        self.assertTrue(self.committed())

    def test_a_reviewer_looks_again_when_the_old_lines_stay(self):
        self.asks, self.replies = "final-review", ["n\n", "y\n"]
        self.assertEqual(self.auto(*NEW)[0], main.STOPPED)
        self.ok("resume", "F001", "--auto")
        self.assertEqual(self.stages(), [*FAST, "final-review", "final-review"])
        self.assertTrue(self.committed())

    def test_a_request_the_owner_cannot_approve_is_never_asked(self):
        self.unattended()
        flow = self.flow()
        del flow.data["pending_scope"]
        saved, cfg = deepcopy(flow.data), deepcopy(flow.cfg)
        other = {**UPDATE, "path": legacy.TEST_PATH}
        cases = {
            "another file than declared": ([other], {}, {}, "needs the exact changes"),
            "no exact lines": ([], {}, {}, "needs the exact changes"),
            "lines that are not there": ([{**UPDATE, "before": LINE.replace("30", "31")}], {}, {}, "exactly once"),
            "lines that do not change": ([{**UPDATE, "after": LINE}], {}, {}, "the same as the old ones"),
            "no route with a plan": ([UPDATE], {}, {"plan": False}, "fast has no plan stage"),
            "a provider the route refuses": ([UPDATE], {"provider_override": {"provider": "codex", "model": None}}, {},
                                             "needs pipeline standard. .* requires cross-provider review"),
        }
        for name, (updates, data, standard, reason) in cases.items():
            with self.subTest(name):
                flow.data.update(data)
                flow.cfg["pipelines"]["standard"].update(standard)
                with self.assertRaisesRegex(Blocked, reason):
                    scope_requests.park(flow, scope_requests.Requested([ENTRY], updates))
                self.assertEqual(flow.data, {**saved, **data})
                for key in data:
                    del flow.data[key]
                flow.cfg["pipelines"] = deepcopy(cfg["pipelines"])


SHOP, SHOP_TEST, NEW_TEST = "src/shop.py", "tests/test_shop.py", "tests/test_new_price.py"
SOURCE = '''PRICES = {"coffee": 30, "tea": 25}


def price(item):
    return PRICES[item]
'''
TEST = '''import unittest

from shop import price


class %s(unittest.TestCase):
    def test_price(self):
        %s
'''
CORRECT = SOURCE.replace("30", "35")


class RealBuildTest(python_project.PythonProject):
    """Coffee goes from 30 to 35. An older test outside the scope fails on the first candidate."""

    new = ("new", "feature", "Coffee costs 35 from today", "--no-check")

    def shop(self, line, first, replies):
        """line: what the older test asserts. first: the developer's first change. replies: the owner's answers."""
        (self.root / SHOP).write_text(SOURCE)
        (self.root / SHOP_TEST).write_text(TEST % ("ShopTest", line))
        self.git("add", "-A")
        self.git("commit", "-qm", "a shop")
        before = "        " + line
        update = {"path": SHOP_TEST, "before": before, "after": before.rpartition(",")[0] + ", 35)",
                  "phase": "before_green", "reason": "The price is 35 now"}
        self.questions, self.replies, answers = [], list(replies), [first, None, CORRECT, CORRECT]
        original = self.models.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            if stage == "refine":
                data["refinement"].update(title="Raise the coffee price to 35", paths=[SHOP], test_files=[NEW_TEST],
                                          implementation_files=[SHOP], red_suite="test_new_price")
            elif stage in {"review", "rereview"}:
                data["verdict"] = "APPROVED"
            elif stage == "tests":
                data["changes"] = [{"path": NEW_TEST, "before": "", "after": TEST % (
                    "NewPriceTest", 'self.assertEqual(price("coffee"), 35, "[F001 regression] new price")')}]
            elif stage in {"implement", "correct"}:
                answer = answers.pop(0)
                if answer is None:
                    data.update(verdict="SCOPE_REQUIRED", changes=[], test_updates=[update], scope_request=[
                        {"operation": "update_existing_test", "path": SHOP_TEST, "reason": "It expects the old price"}])
                else:
                    data["changes"] = [{"path": SHOP, "before": (cwd / SHOP).read_text(), "after": answer}]
            return result

        self.models.invoke = invoke

    def automatic(self, *argv):
        output = StringIO()

        def reply(question):
            if "existing test lines" not in question and "existing lines" not in question:
                return "y\n"  # this command may run the project's own tests
            self.questions.append(question)
            return self.replies.pop(0)

        with patch.object(main.Providers, "ready", return_value=None), \
                patch.object(main.Providers, "invoke", side_effect=self.models.invoke), \
                patch.object(main, "terminal_answer", side_effect=reply), \
                patch.object(main, "at_terminal", return_value=True), \
                patch.object(main, "both_streams_terminal", return_value=True), \
                redirect_stdout(output), redirect_stderr(output):
            code = main.main([*argv, "--auto", "--subscription-only", "--authorize-claude"], self.root)
        return code, output.getvalue()

    def committed(self, path):
        return self.git("show", f"verrun/F001:{path}") + "\n"

    def test_a_changed_requirement_changes_the_older_test_after_a_plan(self):
        self.shop('self.assertEqual(price("coffee"), 30)', CORRECT, ["y\n"])
        code, output = self.automatic(*self.new)
        self.assertEqual(code, 0, output)
        question, = self.questions
        self.assertIn("ShopTest.test_price (failure AssertionError): 35 != 30", question)
        self.assertEqual(self.committed(SHOP), CORRECT)
        self.assertEqual(self.committed(SHOP_TEST), TEST % ("ShopTest", 'self.assertEqual(price("coffee"), 35)'))
        self.assertEqual(self.models.stages, [*FAST, "correct", *PLANNED])

    def test_a_wrong_change_is_corrected_and_the_older_test_stays(self):
        self.shop('self.assertEqual(price("tea"), 25)', SOURCE.replace("30", "35").replace("25", "35"), ["n\n", "y\n"])
        self.assertEqual(self.automatic(*self.new)[0], main.STOPPED)
        code, output = self.automatic("resume", "F001")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.committed(SHOP), CORRECT)
        self.assertEqual(self.committed(SHOP_TEST), TEST % ("ShopTest", 'self.assertEqual(price("tea"), 25)'))
        self.assertEqual(self.models.stages, [*FAST, "correct", "correct", "final-review"])


if __name__ == "__main__":
    unittest.main()
