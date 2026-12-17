"""verrun suggest says that the working tree has uncommitted changes only when they matter for the search.

A tracked file with changes counts, and so does an untracked file that is a source, test or documentation file of
the workspace. With --path only changes inside that folder count. Other untracked files never count. The repository
is the fixture in fixtures/python-project and the provider is simulated, as in test_suggest. No model is called.
"""
import json
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "src"))
sys.path.insert(0, str(TESTS))

import test_suggest as base


class UncommittedChangesTest(base.Suggest):
    def uncommitted(self, *argv):
        """The value of uncommitted_changes in the JSON output of one search with no suggestions."""
        code, output = self.suggest(self.answered(), "--json", *argv)
        self.assertEqual(code, 0, output)
        return json.loads(output)["uncommitted_changes"]

    def test_a_clean_tree_has_no_uncommitted_changes(self):
        self.assertIs(self.uncommitted(), False, "a clean tree has no uncommitted changes")

    def test_an_untracked_picture_at_the_top_is_not_an_uncommitted_change(self):
        (self.root / "picture.png").write_bytes(b"\x89PNG\r\n\x1a\nnot a real picture")
        self.assertIs(self.uncommitted(), False,
                      "[F052 regression] an untracked picture outside the workspace is not an uncommitted change")

    def test_an_untracked_file_outside_the_workspace_is_not_an_uncommitted_change(self):
        (self.root / "docs/notes.txt").write_text("a note that is not part of the workspace\n")
        self.assertIs(self.uncommitted(), False,
                      "[F052 regression] an untracked file the workspace does not select does not count")

    def test_the_record_and_the_printed_line_agree_with_the_json_for_an_untracked_picture(self):
        (self.root / "picture.png").write_bytes(b"\x89PNG\r\n\x1a\nnot a real picture")
        code, output = self.suggest(self.answered())
        self.assertEqual(code, 0, output)
        self.assertIn("with a clean working tree.", output,
                      "[F052 regression] the printed line does not count an untracked picture")
        self.assertIs(self.record()["uncommitted_changes"], False,
                      "[F052 regression] the record does not count an untracked picture")

    def test_an_untracked_source_file_is_an_uncommitted_change(self):
        (self.root / "src/new_module.py").write_text("VALUE = 1\n")
        self.assertIs(self.uncommitted(), True, "an untracked source file of the workspace counts")

    def test_a_changed_tracked_file_is_an_uncommitted_change(self):
        calc = self.root / "src/calc.py"
        calc.write_text(calc.read_text() + "\n# changed and not committed\n")
        self.assertIs(self.uncommitted(), True, "a tracked file with changes counts")

    def test_a_staged_change_to_a_tracked_file_is_an_uncommitted_change(self):
        calc = self.root / "src/calc.py"
        calc.write_text(calc.read_text() + "\n# staged and not committed\n")
        self.git("add", "src/calc.py")
        self.assertIs(self.uncommitted(), True, "a staged change to a tracked file counts")

    def test_with_path_a_change_to_a_tracked_file_outside_the_folder_does_not_count(self):
        (self.root / "README.md").write_text("changed and not committed\n")
        self.assertIs(self.uncommitted("--path", "src"), False,
                      "[F052 regression] with --path src a change to README.md does not count")

    def test_with_path_an_untracked_workspace_file_outside_the_folder_does_not_count(self):
        (self.root / "tests/test_extra.py").write_text("VALUE = 1\n")
        self.assertIs(self.uncommitted("--path", "src"), False,
                      "[F052 regression] with --path src an untracked file under tests/ does not count")

    def test_with_path_a_change_inside_the_folder_counts(self):
        calc = self.root / "src/calc.py"
        calc.write_text(calc.read_text() + "\n# changed and not committed\n")
        self.assertIs(self.uncommitted("--path", "src"), True, "with --path src a change to src/calc.py counts")


if __name__ == "__main__":
    unittest.main()
