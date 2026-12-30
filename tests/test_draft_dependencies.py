"""Order and source requirements of a plan drafted from Markdown. Fixed text: no model, file or Git."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import feature_plan
from verrun.cli_commands import draft_plan
from verrun.core import Blocked


class Rules:
    @staticmethod
    def writable_test(path):
        return path.startswith("tests/")


def draft(*parts, existing=()):
    """Each part is the names of its production files. It also gets a test file of its own."""
    text = "\n".join(f"## Step {number}\n" + "".join(f"- src/{name}.py\n" for name in names)
                     + f"- tests/test_step{number}.py" for number, names in enumerate(parts, 1))
    return draft_plan.document(text, set(existing), Rules)


class DraftDependenciesTest(unittest.TestCase):
    def test_every_part_requires_the_part_before_it_and_the_last_writers_of_its_files(self):
        made = draft(["a"], ["b"], ["c"], ["a", "b"], ["d"])
        for key in ("dependencies", "requires_source"):
            self.assertEqual([part[key] for part in made["parts"]],
                             [[], ["F001"], ["F002"], ["F001", "F002", "F003"], ["F004"]])
        feature_plan.plan(made, set())

    def test_repeated_writes_require_the_latest_writer(self):
        made = draft(["a"], ["a"], ["a", "b"], ["a"])
        self.assertEqual([part["requires_source"] for part in made["parts"]], [[], ["F001"], ["F002"], ["F003"]])
        feature_plan.plan(made, set())

    def test_the_format_and_the_order_of_the_files_stay(self):
        text = "Keep the API.\n## Move sums\nMove them.\n- tests/test_a.py\n- src/b.py\n- src/a.py\n"
        made = draft_plan.document(text, {"src/a.py", "tests/test_a.py"}, Rules)
        self.assertEqual(made, {"version": feature_plan.VERSION, "requirements": ["R1"], "parts": [
            {"id": "F001", "title": "Move sums", "requirements": ["R1"],
             "implementation_files": ["src/b.py", "src/a.py"], "test_files": ["tests/test_a.py"],
             "dependencies": [], "requires_source": [], "carries": ["tests/test_a.py", "src/a.py"],
             "description": "Keep the API.\n\nMove them."}]})

    def test_a_file_of_a_partly_replaced_part_is_refused_with_a_way_out(self):
        with self.assertRaisesRegex(Blocked, r"^parts\[2\] writes a file last written by F001, but F002 has "
                                             r"replaced another file of F001 since\. Join the parts"):
            draft(["a", "b"], ["a"], ["b"])
        for parts in ((["a", "b"], ["a", "b"]), (["a"], ["b"], ["a"], ["b"])):
            with self.subTest(parts=parts):
                feature_plan.plan(draft(*parts), set())

    def test_parts_that_share_the_changelog_do_not_replace_each_other(self):
        """The preview lets later parts add notes. Only the code files of a part can be lost to a later one."""
        text = "\n".join(f"## Step {number}\n- src/{name}.py\n- tests/test_step{number}.py" + note
                         for number, (name, note) in enumerate(
                             [("a", "\n- CHANGELOG.md"), ("b", "\n- CHANGELOG.md"), ("a", ""),
                              ("c", "\n- CHANGELOG.md")], 1))
        made = draft_plan.document(text, {"CHANGELOG.md"}, Rules)
        self.assertEqual([part["requires_source"] for part in made["parts"]],
                         [[], ["F001"], ["F001", "F002"], ["F002", "F003"]])
        feature_plan.plan(made, {"CHANGELOG.md"})

    def test_a_part_without_a_test_or_a_production_file_is_refused_first(self):
        for text in ("## One\n- src/a.py", "## One\n- tests/test_a.py", "## One"):
            with self.subTest(text=text), self.assertRaisesRegex(
                    Blocked, "^F001 needs both implementation and test files"):
                draft_plan.document(text, set(), Rules)


if __name__ == "__main__":
    unittest.main()
