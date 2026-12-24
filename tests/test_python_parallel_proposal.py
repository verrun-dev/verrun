"""The unittest proposal tells the owner how to opt in to a parallel GREEN, and proposes the serial one."""
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import python

TEST_TEXT = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.assertTrue(True)\n"
SERIAL_ARGV = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/tests.xml",
               "--discover", "tests"]
RED_ARGV = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/red.xml", "{test_file}"]


def propose(test_names):
    names = ["src/words.py", *test_names]
    texts = {name: TEST_TEXT for name in test_names}
    with tempfile.TemporaryDirectory() as root:
        return python.recognise(Path(root), names, texts.get, "sample", set(names))


def unittest_check(proposal):
    checks = tomllib.loads(proposal["text"])["quality"]["checks"]
    return next(check for check in checks if check["name"] == "UNITTEST")


class ParallelProposalTest(unittest.TestCase):
    def test_several_test_files_get_the_opt_in_comment_above_the_unittest_argv(self):
        text = propose(["tests/test_a.py", "tests/test_b.py"])["text"]
        lines = text.splitlines()
        name = lines.index('name = "UNITTEST"')
        comment = lines[name + 1:name + 1 + len(python.PARALLEL_COMMENT)]
        self.assertEqual(comment, python.PARALLEL_COMMENT)
        self.assertTrue(all(line.startswith("# ") for line in comment))
        self.assertTrue(lines[name + 1 + len(comment)].startswith("argv = "))
        joined = " ".join(comment)
        self.assertIn('"--jobs", "0"', joined)
        self.assertIn('before "--discover"', joined)
        self.assertIn("independent", joined)
        self.assertIn("process of its own", joined)
        self.assertIn("share a resource", joined)

    def test_several_test_files_name_the_choice_in_the_evidence(self):
        evidence = propose(["tests/test_a.py", "tests/test_b.py"])["evidence"]
        self.assertEqual(evidence[-1], python.PARALLEL_EVIDENCE)
        self.assertIn('"--jobs", "0"', evidence[-1])
        self.assertIn("2 test files in tests/", evidence[0])

    def test_several_test_files_keep_the_serial_argv_red_and_command(self):
        proposal = propose(["tests/test_a.py", "tests/test_b.py"])
        self.assertEqual(unittest_check(proposal)["argv"], SERIAL_ARGV)
        self.assertEqual(tomllib.loads(proposal["text"])["quality"]["red"]["argv"], RED_ARGV)
        self.assertEqual(proposal["commands"], [" ".join(SERIAL_ARGV)])
        self.assertNotIn("--jobs", proposal["commands"][0])

    def test_following_the_comment_gives_a_valid_parallel_argv(self):
        text = propose(["tests/test_a.py", "tests/test_b.py"])["text"]
        opted = text.replace('"build/tests.xml", "--discover"', '"build/tests.xml", "--jobs", "0", "--discover"', 1)
        self.assertNotEqual(opted, text)
        argv = next(check for check in tomllib.loads(opted)["quality"]["checks"]
                    if check["name"] == "UNITTEST")["argv"]
        self.assertEqual(argv, [*SERIAL_ARGV[:-2], "--jobs", "0", "--discover", "tests"])

    def test_one_test_file_gets_no_comment_and_no_extra_evidence(self):
        proposal = propose(["tests/test_a.py"])
        self.assertNotIn("--jobs", proposal["text"])
        lines = proposal["text"].splitlines()
        self.assertTrue(lines[lines.index('name = "UNITTEST"') + 1].startswith("argv = "))
        self.assertEqual(len(proposal["evidence"]), 3)
        self.assertNotIn(python.PARALLEL_EVIDENCE, proposal["evidence"])
        self.assertEqual(unittest_check(proposal)["argv"], SERIAL_ARGV)
        self.assertEqual(proposal["commands"], [" ".join(SERIAL_ARGV)])

    def test_the_comment_is_the_only_difference_between_the_two_texts(self):
        one = propose(["tests/test_a.py"])["text"].splitlines()
        several = propose(["tests/test_a.py", "tests/test_b.py"])["text"].splitlines()
        self.assertEqual([line for line in several if line not in python.PARALLEL_COMMENT], one)


if __name__ == "__main__":
    unittest.main()
