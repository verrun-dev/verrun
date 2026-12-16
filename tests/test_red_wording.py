"""F036: the test writer is told what the RED check really asks for, and the check itself is as strict as before.

The RED runs here are real ones of the engine's own unittest runner on a synthetic project in a temporary folder: no
model, network or provider CLI is used.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_resilience
from verrun import prompts
from verrun.providers import ProcessResult
from verrun.quality import expected_red, junit

MARK = "[F036 regression]"
MARKER = "[F900 regression]"
CHANGED = f'    def test_changed(self):\n        self.assertEqual(shop.total([]), 0, "{MARKER} an empty cart")\n'
STAYS = "    def test_stays(self):\n        self.assertEqual(shop.total([2, 3]), 5)\n"
UNMARKED = "    def test_unmarked(self):\n        self.assertEqual(shop.total([]), 0)\n"
BROKEN = f'    def test_broken(self):\n        raise RuntimeError("{MARKER} never built")\n'
SKIPPED = '    @unittest.skip("later")\n    def test_skipped(self):\n        pass\n'
SOURCE = "def total(prices):\n    return sum(prices) if prices else None\n"


class RedCheckTest(unittest.TestCase):
    def red(self, *tests, new=True):
        """Whether RED accepts a test file with these tests, run on code that returns None for an empty cart."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "tests").mkdir()
            (root / "shop.py").write_text(SOURCE)
            (root / "tests/test_shop.py").write_text(
                "import sys\nimport unittest\n\nsys.path.insert(0, \".\")\nimport shop\n\n\nclass ShopTest(unittest.TestCase):\n" + "\n".join(tests))
            run = subprocess.run([sys.executable, "-B", str(SRC / "verrun/unittest_junit.py"), "--output", "red.xml",
                                  "tests/test_shop.py"], cwd=root, capture_output=True, text=True)
            counts, failures = junit([root / "red.xml"])
        task = {"red_suite": "test_shop", "red_marker": MARKER, "red_file_new": new}
        return expected_red(ProcessResult([], run.returncode, 0, run.stdout, run.stderr), counts, failures, task, {})

    def test_a_new_test_of_behaviour_that_stays_may_pass_beside_one_that_fails(self):
        for new in (True, False):
            self.assertTrue(self.red(CHANGED, STAYS, new=new), f"RED accepts a guard that passes, new file: {new}")

    def test_the_guarantees_of_red_are_as_before(self):
        self.assertTrue(self.red(CHANGED), "fixture: a marked assertion failure alone is a RED")
        for name, tests in (("nothing fails", (STAYS,)), ("a failure without the marker", (CHANGED, UNMARKED)),
                            ("an error", (CHANGED, BROKEN)), ("a skipped test", (CHANGED, SKIPPED))):
            self.assertFalse(self.red(*tests), f"RED refuses: {name}")
        self.assertFalse(self.red(CHANGED, new=False), "RED refuses: no test of an existing file passed")


class RedWordingTest(unittest.TestCase):
    def check(self, text):
        for phrase in ("what the change adds or fixes must fail on an assertion", "at least one must",
                       "behavior that stays may pass", "No test may be skipped or end in an error",
                       "every existing test must"):
            self.assertIn(phrase.casefold(), text.casefold(), f"{MARK} the test writer is told: {phrase}")
        for phrase in ("the new tests must fail", "Every new test must fail"):
            self.assertNotIn(phrase.casefold(), text.casefold(), f"{MARK} and never that all new tests must fail")

    def test_the_instruction_asks_for_what_red_checks(self):
        text = prompts.fill("tests-red", marker=MARKER, assertion="", example="")
        self.check(text)
        self.assertIn(f"Put {MARKER} in the failure message argument of every assertion expected to fail", text)


class RedFeedbackTest(test_resilience.Fixture):
    def test_the_answer_to_a_refused_red_asks_for_the_same(self):
        self.base.gates = test_resilience.RedGates([test_resilience.RED_FAILURE])
        with redirect_stdout(StringIO()):
            self.base.approved_flow().advance()
        prompt, = [prompt for prompt in self.providers.inputs if "previous test proposal was rejected" in prompt]
        feedback = prompt.split("previous test proposal was rejected", 1)[1]
        RedWordingTest.check(self, feedback)


if __name__ == "__main__":
    unittest.main()
