"""The pytest proposal reads pytest 9's pytest.toml and the native [tool.pytest] table in pyproject.toml."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import pytest as plugin

DECLARED = "pytest is declared or imported by the project"
NO_CODE = '"""no code"""\n'
SRC = "-o pythonpath=src"


def propose(files, unreadable=()):
    """The proposal for synthetic files written to a temporary repository, and the names read, in order."""
    files = {"src/words.py": "", "tests/test_a.py": NO_CODE, **files}
    reads = []

    def read(name):
        reads.append(name)
        if name in unreadable:
            raise OSError("unreadable")
        return files[name]

    with tempfile.TemporaryDirectory() as root:
        for name, text in files.items():
            path = Path(root, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return plugin.recognise(Path(root), list(files), read, "sample", set(files)), reads


def workspace_files(proposal):
    return next(line for line in proposal["text"].splitlines() if line.startswith("files = "))


class PytestTomlTest(unittest.TestCase):
    def test_pytest_toml_chooses_pytest_even_when_empty_invalid_or_unreadable(self):
        for text, unreadable in (("", ()), ("[pytest]\n", ()), ('[pytest]\naddopts = ["-q"]\n', ()),
                                 ('pytest = "yes"\n', ()), ("[pytest\n", ()), ("[pytest]\n", ("pytest.toml",))):
            with self.subTest(text=text, unreadable=unreadable):
                proposal, reads = propose({"pytest.toml": text}, unreadable=unreadable)
                self.assertEqual(proposal["evidence"][0].split(" · ")[0], DECLARED)
                self.assertEqual(reads, ["pytest.toml"])
                self.assertIn(SRC, proposal["commands"][0])

    def test_pytest_toml_comes_before_every_other_configuration(self):
        others = {"pytest.ini": "[pytest]\npythonpath = lib\n",
                  "pyproject.toml": '[tool.pytest]\npythonpath = ["lib"]\n',
                  "tox.ini": "[pytest]\npythonpath = lib\n", "setup.cfg": "[tool:pytest]\npythonpath = lib\n"}
        proposal, reads = propose({**others, "pytest.toml": ""})
        self.assertEqual(reads, ["pytest.toml"])
        self.assertIn(SRC, proposal["commands"][0])

    def test_a_pythonpath_in_pytest_toml_is_respected(self):
        proposal, _ = propose({"pytest.toml": '[pytest]\npythonpath = ["lib"]\n'})
        self.assertNotIn("pythonpath", proposal["commands"][0])
        self.assertNotIn("pythonpath", proposal["text"])

    def test_a_pythonpath_outside_the_pytest_table_keeps_the_src_option(self):
        for text in ('pythonpath = ["lib"]\n', '[pytest]\n# pythonpath = ["lib"]\n\n[other]\npythonpath = ["lib"]\n'):
            with self.subTest(text=text):
                proposal, _ = propose({"pytest.toml": text})
                self.assertIn(SRC, proposal["commands"][0])

    def test_an_existing_pytest_toml_is_a_working_file(self):
        proposal, _ = propose({"pytest.toml": "[pytest]\n"})
        self.assertIn('"pytest.toml"', workspace_files(proposal))
        proposal, _ = propose({"pytest.ini": "[pytest]\n"})
        self.assertNotIn("pytest.toml", workspace_files(proposal))
        self.assertIn('"pytest.ini"', workspace_files(proposal))


class NativePyprojectTest(unittest.TestCase):
    def test_native_values_under_tool_pytest_choose_pytest(self):
        for text in ('[tool.pytest]\nminversion = "9.0"\n', 'tool = { pytest = { addopts = ["-q"] } }\n'):
            with self.subTest(text=text):
                proposal, reads = propose({"pyproject.toml": text})
                self.assertEqual(proposal["evidence"][0].split(" · ")[0], DECLARED)
                self.assertEqual(reads, ["pyproject.toml"])
                self.assertIn(SRC, proposal["commands"][0])

    def test_a_native_pythonpath_is_respected(self):
        proposal, _ = propose({"pyproject.toml": '[tool.pytest]\npythonpath = ["lib"]\n'})
        self.assertNotIn("pythonpath", proposal["commands"][0])

    def test_ini_options_still_work_but_two_active_formats_conflict(self):
        proposal, _ = propose({"pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["lib"]\n'})
        self.assertNotIn("pythonpath", proposal["commands"][0])
        both = '[tool.pytest]\nminversion = "9.0"\n\n[tool.pytest.ini_options]\npythonpath = ["lib"]\n'
        for sample in (NO_CODE, "import pytest"):
            proposal, _ = propose({"pyproject.toml": both, "tests/test_a.py": sample})
            self.assertIsInstance(proposal, str)
            self.assertIn("Choose one format", proposal)

    def test_a_tool_pytest_table_without_settings_does_not_choose_pytest(self):
        for text in ("[tool.pytest]\n", '[tool.pytest]\nini_options = "-q"\n', '[tool]\npytest = "yes"\n',
                     '[pytest]\nminversion = "9.0"\n'):
            with self.subTest(text=text):
                proposal, _ = propose({"pyproject.toml": text})
                self.assertIsNone(proposal)


if __name__ == "__main__":
    unittest.main()
