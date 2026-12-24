"""The pytest proposal rests on parsed code in a sample of the test files, never on text that looks like code."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import pytest as plugin

IMPORTED = "pytest is declared or imported by the project"
FUNCTIONS = "Top-level test functions can run with pytest"
FUNCTION = "def test_it():\n    assert True\n"


def propose(files):
    """The proposal for synthetic files, and the names read, in order."""
    files = {"src/words.py": "", **files}
    reads = []

    def read(name):
        reads.append(name)
        return files.get(name)

    with tempfile.TemporaryDirectory() as root:
        return plugin.recognise(Path(root), list(files), read, "sample", set(files)), reads


def reason(text):
    proposal, _ = propose({"tests/test_a.py": text})
    return proposal and proposal["evidence"][0].split(" · ")[0]


class PytestCodeTest(unittest.TestCase):
    def test_absolute_imports_of_pytest_count(self):
        for text in ("import pytest\n", "import os, pytest\n", "import pytest.mark as m\n",
                     "from pytest import fixture\n", "from pytest.monkeypatch import MonkeyPatch\n",
                     "def helper():\n    import pytest\n"):
            with self.subTest(text=text):
                self.assertEqual(reason(text), IMPORTED)

    def test_a_synchronous_module_level_test_function_counts(self):
        self.assertEqual(reason(FUNCTION), FUNCTIONS)
        self.assertEqual(reason("def  test_spaced ( ):\n    assert True\n"), FUNCTIONS)

    def test_text_that_only_looks_like_pytest_does_not_count(self):
        for text in ('"""Example:\n\nimport pytest\n\ndef test_fake():\n    pass\n"""\n',
                     'SAMPLE = """\nimport pytest\ndef test_fake():\n    assert True\n"""\n',
                     "# import pytest\n# def test_fake():\nvalue = 1\n",
                     "from . import pytest\n", "from .pytest import fixture\n",
                     "import pytest_mock\n", "from pytest_mock import MockerFixture\n",
                     "def outer():\n    def test_inner():\n        pass\n",
                     "class Tests:\n    def test_method(self):\n        pass\n",
                     "async def test_later():\n    pass\n",
                     "from unittest import mock\n\nPATCH = mock.patch('pytest.main')\n",
                     "import pytest\ndef test_broken(:\n", "import pytest\n\0"):
            with self.subTest(text=text):
                self.assertIsNone(reason(text))


class PytestSampleTest(unittest.TestCase):
    def test_settings_that_choose_pytest_leave_the_test_files_unread(self):
        for config in ({"pytest.ini": "[pytest]\n"}, {"pyproject.toml": "[tool.pytest.ini_options]\n"},
                       {"setup.cfg": "[pytest]\n"}):
            with self.subTest(config=config):
                proposal, reads = propose({**config, "tests/test_a.py": '"""no code"""\n'})
                self.assertTrue(proposal["evidence"][0].startswith(IMPORTED))
                self.assertEqual(reads, list(config))

    def test_reading_stops_at_the_first_import(self):
        files = {"tests/test_a.py": FUNCTION, "tests/test_b.py": "import pytest\n", "tests/test_c.py": FUNCTION}
        proposal, reads = propose(files)
        self.assertEqual(reads, ["tests/test_a.py", "tests/test_b.py"])
        self.assertEqual(proposal["evidence"][0], f"{IMPORTED} · 3 test files in tests/")

    def test_an_import_after_a_function_still_gives_the_import_reason(self):
        proposal, _ = propose({"tests/test_a.py": FUNCTION, "tests/test_b.py": "from pytest import raises\n"})
        self.assertTrue(proposal["evidence"][0].startswith(IMPORTED))

    def test_at_most_twenty_test_files_are_read(self):
        files = {f"tests/test_{number:02}.py": "VALUE = 1\n" for number in range(25)}
        files["tests/test_24.py"] = "import pytest\n"
        proposal, reads = propose(files)
        self.assertIsNone(proposal)
        self.assertEqual(reads, list(files)[:20])

    def test_functions_alone_keep_their_reason_and_the_command(self):
        proposal, reads = propose({"tests/test_a.py": FUNCTION, "tests/b_test.py": "VALUE = 1\n"})
        self.assertEqual(reads, ["tests/test_a.py", "tests/b_test.py"])
        self.assertEqual(proposal["evidence"][0], f"{FUNCTIONS} · 2 test files in tests/")
        self.assertEqual(proposal["commands"], ["python3 -B -m pytest -o junit_family=xunit2 -o pythonpath=src "
                                                "--junitxml=build/tests.xml tests"])
        self.assertIn("configured plugins remain enabled", proposal["evidence"][1])

    def test_a_configured_pythonpath_is_not_repeated(self):
        proposal, _ = propose({"pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
                               "tests/test_a.py": FUNCTION})
        self.assertNotIn("pythonpath=src", proposal["commands"][0])

    def test_the_folder_diagnoses_are_kept(self):
        cases = (({"tests/test_a.py": FUNCTION, "other/test_b.py": FUNCTION},
                  "its pytest tests are not in one folder at the top of the repository"),
                 ({"tests/test_a.py": FUNCTION, "test_top.py": FUNCTION},
                  "its pytest tests are not in one folder at the top of the repository"),
                 ({"tests/test_a.py": FUNCTION, "top.py": ""},
                  "its pytest project has no separate Python source folder"),
                 ({"tests/test_a.py": FUNCTION, "build/out.txt": ""},
                  "it keeps files in build/, where the test reports would be written"))
        for files, expected in cases:
            with self.subTest(expected=expected, files=sorted(files)):
                self.assertEqual(propose(files)[0], expected)

    def test_no_pytest_code_gives_no_proposal_and_no_diagnosis(self):
        self.assertEqual(propose({"tests/test_a.py": "import unittest\n", "other/test_b.py": "VALUE = 1\n"})[0], None)


if __name__ == "__main__":
    unittest.main()
