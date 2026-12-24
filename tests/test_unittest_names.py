"""Init recognises the unittest file names the engine's runner discovers, and no helper or production file."""
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import python

UNITTEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.assertTrue(True)\n"
PLAIN = "def helper():\n    return 1\n"
PYTEST = "import pytest\n\n\ndef test_it():\n    assert True\n"
ONE_FOLDER = "its Python tests are not in one folder at the top of the repository"


def propose(tests, sources=("src/words.py",)):
    """tests maps each test file name to its text. The second value is the files that were read, in order."""
    names = sorted([*sources, *tests])
    read = []

    def reader(name):
        read.append(name)
        return tests.get(name, PLAIN)

    with tempfile.TemporaryDirectory() as root:
        return python.recognise(Path(root), names, reader, "sample", set(names)), read


def argvs(proposal):
    quality = tomllib.loads(proposal["text"])["quality"]
    return quality["red"]["argv"], quality["checks"][0]["argv"]


class UnittestNamesTest(unittest.TestCase):
    def test_runner_names_directly_in_the_test_folder_are_recognised(self):
        for name in ("tests/test.py", "tests/testCalc.py", "tests/test2.py", "test/testA_b9.py", "test/test.py"):
            with self.subTest(name=name):
                proposal, _ = propose({name: UNITTEST})
                self.assertEqual(proposal["shape"], "a Python project tested with unittest")
                self.assertIn(name, proposal["evidence"][0])

    def test_other_names_and_places_are_not_tests(self):
        for name in ("tests/testing.py", "tests/testcalc.py", "tests/tests.py", "tests/test-a.py", "tests/testÅ.py",
                     "tests/testCalc.pyw", "tests/sub/testCalc.py", "spec/testCalc.py", "src/testCalc.py",
                     "src/tests/testCalc.py", "testCalc.py", "test.py"):
            with self.subTest(name=name):
                proposal, read = propose({name: UNITTEST})
                self.assertIsNone(proposal)
                self.assertEqual(read, [])

    def test_the_proposal_is_the_one_a_test_underscore_file_gives(self):
        old, _ = propose({"tests/test_calc.py": UNITTEST})
        new, _ = propose({"tests/testCalc.py": UNITTEST})
        self.assertEqual(new["text"], old["text"])
        self.assertEqual(new["commands"], old["commands"])
        red, green = argvs(new)
        self.assertEqual(red[-1], "{test_file}")
        self.assertEqual(green[-2:], ["--discover", "tests"])

    def test_unittest_is_still_required(self):
        self.assertIsNone(propose({"tests/testCalc.py": PLAIN})[0])
        self.assertIsNone(propose({"tests/test.py": PYTEST})[0])

    def test_the_old_refusals_stay_when_a_test_underscore_file_exists(self):
        proposal, _ = propose({"tests/test_a.py": PLAIN, "tests/testCalc.py": PLAIN})
        self.assertEqual(proposal, "its Python tests show no unittest runner or test case")
        proposal, _ = propose({"tests/test_a.py": PYTEST, "tests/testCalc.py": PLAIN})
        self.assertEqual(proposal, "its tests use pytest and need a pytest configuration")

    def test_both_kinds_are_counted_and_a_later_file_can_show_unittest(self):
        proposal, read = propose({"tests/test_a.py": PLAIN, "tests/testCalc.py": UNITTEST})
        self.assertEqual(read, ["tests/test_a.py", "tests/testCalc.py"])
        self.assertEqual(proposal["evidence"][0], "2 test files in tests/: unittest is used in tests/testCalc.py")
        self.assertEqual(proposal["evidence"][-1], python.PARALLEL_EVIDENCE)

    def test_test_underscore_files_are_read_first_and_at_most_twenty_files(self):
        extra = {f"tests/testA{number:02}.py": UNITTEST for number in range(30)}
        named = {f"tests/test_z{number:02}.py": PLAIN for number in range(20)}
        proposal, read = propose({**extra, **named})
        self.assertEqual(read, sorted(named))
        self.assertEqual(proposal, "its Python tests show no unittest runner or test case")
        proposal, read = propose({**extra, **dict(list(named.items())[:19])})
        self.assertEqual(len(read), 20)
        self.assertEqual(read[-1], "tests/testA00.py")
        self.assertIn("49 test files in tests/: unittest is used in tests/testA00.py", proposal["evidence"])

    def test_two_test_folders_give_no_partial_suite(self):
        for tests in ({"tests/test_a.py": UNITTEST, "test/testCalc.py": UNITTEST},
                      {"test/test.py": UNITTEST, "tests/test2.py": UNITTEST},
                      {"spec/test_a.py": UNITTEST, "tests/testCalc.py": UNITTEST}):
            with self.subTest(tests=sorted(tests)):
                proposal, read = propose(tests)
                self.assertEqual(proposal, ONE_FOLDER)
                self.assertEqual(read, [])

    def test_a_helper_beside_the_tests_is_not_counted(self):
        proposal, read = propose({"tests/test_a.py": UNITTEST, "tests/testing.py": UNITTEST})
        self.assertEqual(read, ["tests/test_a.py"])
        self.assertTrue(proposal["evidence"][0].startswith("1 test file in tests/"))
        self.assertNotIn("--jobs", proposal["text"])


if __name__ == "__main__":
    unittest.main()
