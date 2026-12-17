"""The prompt that drafts README.md and AGENTS.md asks for lasting rules, not for an inventory of today's files.

No model, network or provider CLI is involved: the repositories are synthetic Python projects in a temporary
folder, and only the prompt text is built and read.
"""
from pathlib import Path
import re
import tempfile
import unittest

from init_support import python_repository  # noqa: E402  (puts src on sys.path)

from verrun import initialize  # noqa: E402

WANTED = ["README.md", "AGENTS.md"]
FEW = "few source files"
OBSERVED_IN_FEW = "observed in few"
NO_LIST = re.compile(r"\b(do not|don't|never)\s+list\b")


def flat(text):
    """The prompt with its whitespace folded and in lower case, so a line break does not split a phrase."""
    return " ".join(text.split()).lower()


class DraftText(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def two_files(self):
        return python_repository(self.folder / "calc")

    def ten_files(self):
        root = python_repository(self.folder / "calc")
        for number in range(1, 9):
            (root / f"src/calc/m{number}.py").write_text(f"def value{number}():\n    return {number}\n")
        return root

    def prompt(self, root):
        return initialize.prompt_for(initialize.ENGINE, initialize.discover(root), WANTED)

    def source_count(self, root):
        groups = initialize.discover(root)["groups"]
        return len(groups["sources"]) + len(groups["tests"])

    def test_two_source_files_prompt_says_few_source_files(self):
        root = self.two_files()
        self.assertEqual(2, self.source_count(root), "the fixture has two source files")
        text = flat(self.prompt(root))
        self.assertIn(FEW, text, "[F049 regression] with two source files the prompt says there are few source files")
        self.assertIn(OBSERVED_IN_FEW, text,
                      "[F049 regression] observed style is to be written as observed in few files, not as a rule")

    def test_ten_source_files_prompt_has_no_few_files_statement(self):
        root = self.ten_files()
        self.assertEqual(10, self.source_count(root), "the fixture has ten source files")
        text = flat(self.prompt(root))
        self.assertNotIn(FEW, text, "[F049 regression] with ten source files the few-files statement is left out")

    def test_both_prompts_ask_for_no_inventory_of_todays_files(self):
        for name, build in (("two", self.two_files), ("ten", self.ten_files)):
            with self.subTest(files=name):
                self.folder = Path(tempfile.mkdtemp(dir=self.folder))
                text = flat(self.prompt(build()))
                self.assertRegex(text, NO_LIST,
                                 "[F049 regression] the prompt tells the model not to list the files of today")
                self.assertIn("currently", text,
                              "[F049 regression] the prompt warns against words such as currently about a folder")

    def test_prompt_separates_stated_rules_from_observed_code(self):
        for name, build in (("two", self.two_files), ("ten", self.ten_files)):
            with self.subTest(files=name):
                self.folder = Path(tempfile.mkdtemp(dir=self.folder))
                text = flat(self.prompt(build()))
                self.assertIn("rule", text,
                              "[F049 regression] the prompt speaks of rules the repository states")
                self.assertIn("observed", text,
                              "[F049 regression] the prompt keeps what is only observed in the code apart")


if __name__ == "__main__":
    unittest.main()
