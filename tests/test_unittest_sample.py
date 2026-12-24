"""Recognising unittest reads a sample of the test files in order and stops at the first that uses it."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import python

UNITTEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    pass\n"
PYTEST = "import pytest\n\n\ndef test_x():\n    assert True\n"
PLAIN = "from unittest.mock import patch\n\n\ndef test_x():\n    assert 'import unittest'\n"


class UnittestSampleTest(unittest.TestCase):
    def recognise(self, texts):
        """texts is one entry per test file, in order. Returns the result and the names read."""
        names = [f"tests/test_{index:02}.py" for index in range(len(texts))]
        files, seen = dict(zip(names, texts)), []

        def read(name):
            seen.append(name)
            return files[name]

        with tempfile.TemporaryDirectory() as root:
            return python.recognise(Path(root), ["src/app.py", *names], read, "demo", set()), seen

    def test_one_file_keeps_its_text_and_is_read_once(self):
        result, seen = self.recognise([UNITTEST])
        self.assertEqual(["tests/test_00.py"], seen)
        self.assertEqual("1 test file in tests/ that import unittest, such as tests/test_00.py", result["evidence"][0])

    def test_reading_stops_at_the_first_file_that_uses_unittest(self):
        result, seen = self.recognise([PLAIN, PYTEST, None, UNITTEST, UNITTEST, PLAIN])
        self.assertEqual([f"tests/test_0{index}.py" for index in range(4)], seen)
        self.assertEqual("6 test files in tests/: unittest is used in tests/test_03.py", result["evidence"][0])
        self.assertNotIn("that import unittest", "\n".join(result["evidence"]))

    def test_at_most_twenty_files_are_read(self):
        result, seen = self.recognise([PLAIN] * 20 + [UNITTEST])
        self.assertEqual(20, len(seen))
        self.assertEqual("its Python tests show no unittest runner or test case", result)

    def test_pytest_is_reported_only_when_no_file_uses_unittest(self):
        result, seen = self.recognise([None, PYTEST, PLAIN])
        self.assertEqual(3, len(seen))
        self.assertEqual("its tests use pytest and need a pytest configuration", result)

    def test_a_file_that_cannot_be_read_or_only_mocks_is_no_match(self):
        result, _ = self.recognise([None, PLAIN, "def broken(:\n"])
        self.assertEqual("its Python tests show no unittest runner or test case", result)


if __name__ == "__main__":
    unittest.main()
