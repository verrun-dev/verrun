"""write_golden_prompts.py makes a folder hold exactly the golden prompt files the engine's wording gives now.

No model and no network: the prompts are built for the synthetic tasks of test_prompts.py. Every test works on a
copy of tests/golden/prompts in a scratch directory, so the files of the repository are only read.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "src"))
sys.path.insert(0, str(TESTS))

import test_prompts
import write_golden_prompts


class WriteGoldenPromptsTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.copy = Path(scratch.name) / "prompts"
        shutil.copytree(test_prompts.GOLDEN, self.copy)

    def files(self, directory):
        return {path.name: path.read_bytes() for path in sorted(directory.iterdir())}

    def test_current_files_are_left_alone(self):
        self.assertEqual([], write_golden_prompts.write(self.copy))
        self.assertEqual(self.files(test_prompts.GOLDEN), self.files(self.copy))

    def test_an_outdated_a_missing_and_a_stray_file_are_put_right(self):
        (self.copy / "plan.txt").write_bytes(b"An older wording.\n")
        (self.copy / "review.txt").unlink()
        (self.copy / "no-such-variant.txt").write_bytes(b"Left behind by a variant that is gone.\n")
        self.assertEqual(["no-such-variant.txt", "plan.txt", "review.txt"], write_golden_prompts.write(self.copy))
        self.assertEqual(self.files(test_prompts.GOLDEN), self.files(self.copy))

    def test_a_file_that_is_no_prompt_file_is_not_touched(self):
        (self.copy / "NOTES.md").write_bytes(b"Not a golden prompt.\n")
        self.assertEqual([], write_golden_prompts.write(self.copy))
        self.assertEqual(b"Not a golden prompt.\n", (self.copy / "NOTES.md").read_bytes())

    def test_a_folder_that_does_not_exist_gets_every_file(self):
        fresh = self.copy.parent / "fresh"
        self.assertEqual(sorted(f"{name}.txt" for name in test_prompts.VARIANTS), write_golden_prompts.write(fresh))
        self.assertEqual(self.files(test_prompts.GOLDEN), self.files(fresh))

    def test_the_command_prints_the_names_it_changed_and_then_nothing(self):
        (self.copy / "plan.txt").write_bytes(b"An older wording.\n")
        command = [sys.executable, "-B", str(TESTS / "write_golden_prompts.py"), str(self.copy)]
        first = subprocess.run(command, capture_output=True, text=True, timeout=120)
        second = subprocess.run(command, capture_output=True, text=True, timeout=120)
        self.assertEqual((0, "plan.txt\n", ""), (first.returncode, first.stdout, first.stderr))
        self.assertEqual((0, "", ""), (second.returncode, second.stdout, second.stderr))
        self.assertEqual(self.files(test_prompts.GOLDEN), self.files(self.copy))


if __name__ == "__main__":
    unittest.main()
