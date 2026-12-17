"""verrun suggest says when a suggestion only touches tests, and that a passing test then means no fix is needed.

A suggestion whose files are all test files gets test_only true in the JSON output and one fixed line from the
engine in the text output. A suggestion that also names a production file gets neither. The prompt asks the model
to say so in the verification text. The repository is the fixture in fixtures/python-project and the provider is
simulated, as in test_suggest. No model is called.
"""
import json
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "src"))
sys.path.insert(0, str(TESTS))

import test_suggest as base

SAYS_ONLY_TESTS = "only adds tests"
NO_FIX = "no production change is needed"


class TestOnlySuggestionTest(base.Suggest):
    def shown(self, item):
        """The text output of one search that answers with the given suggestion."""
        code, output = self.suggest(self.answered(item))
        self.assertEqual(code, 0, "[F053] the search succeeds: " + output)
        self.assertEqual(len(self.provider.calls), 1, "[F053] the text output takes exactly one model call")
        return output

    def kept(self, item):
        """The one kept suggestion in the JSON output of one search that answers with the given suggestion."""
        code, output = self.suggest(self.answered(item), "--json")
        self.assertEqual(code, 0, "[F053] the search succeeds: " + output)
        self.assertEqual(len(self.provider.calls), 1, "[F053] the JSON output takes exactly one model call")
        found = json.loads(output)["suggestions"]
        self.assertEqual(len(found), 1, "[F053] the suggestion is kept: " + output)
        return found[0]

    def test_a_suggestion_with_only_test_files_is_marked_and_gets_the_line(self):
        item = base.suggestion(files=["tests/test_calc.py"])
        output = self.shown(item)
        self.assertIn(SAYS_ONLY_TESTS, output,
                      "[F053 regression] a suggestion with only test files says that it only adds tests")
        self.assertIn(NO_FIX, output,
                      "[F053 regression] a suggestion with only test files says that no production change is needed")
        self.assertIs(self.kept(item).get("test_only"), True,
                      "[F053 regression] a suggestion with only test files has test_only true in the JSON output")

    def test_a_suggestion_that_names_a_production_file_is_not_marked(self):
        item = base.suggestion(files=["src/calc.py", "tests/test_calc.py"])
        output = self.shown(item)
        self.assertNotIn(SAYS_ONLY_TESTS, output, "[F053] a suggestion with a production file gets no test-only line")
        self.assertNotIn(NO_FIX, output, "[F053] a suggestion with a production file gets no test-only line")
        self.assertIs(self.kept(item).get("test_only"), False,
                      "[F053 regression] a suggestion with a production file has test_only false in the JSON output")

    def test_the_prompt_asks_a_test_only_suggestion_to_say_so(self):
        code, output = self.suggest(self.answered(base.suggestion()))
        self.assertEqual(code, 0, "[F053] the search succeeds: " + output)
        self.assertEqual(len(self.provider.calls), 1, "[F053] the search takes exactly one model call")
        prompt = self.provider.calls[0]["prompt"]
        self.assertIn("only adds or changes tests", prompt,
                      "[F053 regression] the prompt asks a suggestion that only touches tests to say so")
        self.assertIn(NO_FIX, prompt,
                      "[F053 regression] the prompt says that a passing test means no production change is needed")


if __name__ == "__main__":
    unittest.main()
