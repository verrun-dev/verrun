"""The pytest proposal reads pytest's settings from parsed configuration sections, never from text that looks like one."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import pytest as plugin

DECLARED = "pytest is declared or imported by the project"
FUNCTIONS = "Top-level test functions can run with pytest"
FUNCTION = "def test_it():\n    assert True\n"
NO_CODE = '"""no code"""\n'
SRC = "-o pythonpath=src"


def propose(files, source="src/words.py", unreadable=()):
    """The proposal for synthetic files, and the names read, in order."""
    files = {source: "", **files}
    reads = []

    def read(name):
        reads.append(name)
        if name in unreadable:
            raise OSError("unreadable")
        return files.get(name)

    with tempfile.TemporaryDirectory() as root:
        return plugin.recognise(Path(root), list(files), read, "sample", set(files)), reads


def reason(proposal):
    return proposal["evidence"][0].split(" · ")[0]


class DeclaredTest(unittest.TestCase):
    def test_a_parsed_pytest_section_chooses_pytest_without_reading_the_tests(self):
        configs = ({"pyproject.toml": "[tool.pytest.ini_options]\n"},
                   {"pyproject.toml": '["tool"."pytest".\'ini_options\']\nminversion = "7.0"\n'},
                   {"pyproject.toml": "tool = { pytest = { ini_options = {} } }\n"},
                   {"pyproject.toml": "[tool.pytest]\nini_options = { addopts = \"-q\" }\n"},
                   {"pytest.ini": "[pytest]\naddopts = -q\n"},
                   {"tox.ini": "[tox]\nenvlist = py\n\n[pytest]\n"},
                   {"setup.cfg": "[metadata]\nname = x\n\n[tool:pytest]\naddopts = -q\n"},
                   {"setup.cfg": "[pytest]\n"})
        for config in configs:
            with self.subTest(config=config):
                proposal, reads = propose({**config, "tests/test_a.py": NO_CODE})
                self.assertEqual(reason(proposal), DECLARED)
                self.assertEqual(reads, list(config))

    def test_pytest_ini_chooses_pytest_when_empty_invalid_or_unreadable(self):
        for text, unreadable in (("", ()), ("addopts = -q\n", ()), ("[pytest\n", ()), ("[pytest]\n", ("pytest.ini",))):
            with self.subTest(text=text, unreadable=unreadable):
                proposal, _ = propose({"pytest.ini": text, "tests/test_a.py": NO_CODE}, unreadable=unreadable)
                self.assertEqual(reason(proposal), DECLARED)
                self.assertIn(SRC, proposal["commands"][0])

    def test_text_that_only_looks_like_a_pytest_section_does_not_choose_pytest(self):
        configs = ({"pyproject.toml": "# [tool.pytest.ini_options]\n[project]\nname = \"x\"\n"},
                   {"pyproject.toml": '[project]\ndescription = """\n[tool.pytest.ini_options]\n[pytest]\n"""\n'},
                   {"pyproject.toml": "[pytest]\naddopts = \"-q\"\n"},
                   {"pyproject.toml": "[tool.pytest.ini_options]\nbroken = \n"},
                   {"pyproject.toml": "[tool]\npytest = \"yes\"\n"},
                   {"pyproject.toml": "[tool.pytest]\nini_options = \"-q\"\n"},
                   {"setup.cfg": "# [pytest]\n[metadata]\ndescription = [tool:pytest]\n"},
                   {"setup.cfg": "[tool:pytest\n"},
                   {"tox.ini": "[tool:pytest]\n\n[testenv]\ncommands = pytest\n"},
                   {"setup.py": 'TEXT = """\n[pytest]\n[tool.pytest.ini_options]\n"""\n'},
                   {"requirements.txt": "coverage[pytest]\npytest\n", "requirements-dev.txt": "pytest\n"})
        for config in configs:
            with self.subTest(config=config):
                proposal, reads = propose({**config, "tests/test_a.py": NO_CODE})
                self.assertIsNone(proposal)
                self.assertNotIn("setup.py", reads)
                self.assertNotIn("requirements.txt", reads)
                self.assertNotIn("requirements-dev.txt", reads)

    def test_an_invalid_or_unreadable_configuration_leaves_the_sample_of_the_tests(self):
        for name, text in (("pyproject.toml", "[tool.pytest.ini_options\n"), ("setup.cfg", "no section\n"),
                           ("tox.ini", "[pytest]\n")):
            with self.subTest(name=name):
                unreadable = (name,) if name == "tox.ini" else ()
                proposal, reads = propose({name: text, "tests/test_a.py": FUNCTION}, unreadable=unreadable)
                self.assertEqual(reason(proposal), FUNCTIONS)
                self.assertEqual(reads, [name, "tests/test_a.py"])
                self.assertIn(SRC, proposal["commands"][0])


class PythonpathTest(unittest.TestCase):
    def test_an_explicit_pytest_pythonpath_is_respected(self):
        configs = ({"pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["lib"]\n'},
                   {"pyproject.toml": 'tool = { pytest = { ini_options = { "pythonpath" = "src" } } }\n'},
                   {"pytest.ini": "[pytest]\npythonpath = lib\n"},
                   {"pytest.ini": "[pytest]\npythonpath =\n    src\n    lib\n"},
                   {"tox.ini": "[pytest]\npythonpath=src\n"},
                   {"setup.cfg": "[tool:pytest]\npythonpath = .\n"},
                   {"setup.cfg": "[pytest]\npythonpath = src\n"})
        for config in configs:
            with self.subTest(config=config):
                proposal, _ = propose({**config, "tests/test_a.py": FUNCTION})
                self.assertNotIn("pythonpath", proposal["commands"][0])
                self.assertNotIn("pythonpath", proposal["text"])

    def test_a_pythonpath_that_is_not_a_pytest_setting_keeps_the_src_option(self):
        configs = ({"pyproject.toml": '[tool.pytest.ini_options]\n# pythonpath = ["src"]\naddopts = "pythonpath = src"\n'},
                   {"pyproject.toml": '[tool.pytest.ini_options]\n\n[tool.other]\npythonpath = ["src"]\n'},
                   {"pyproject.toml": '[tool.pytest.ini_options]\nmarkers = """\npythonpath = src\n"""\n'},
                   {"pytest.ini": "[pytest]\n# pythonpath = src\n; pythonpath = src\n"},
                   {"pytest.ini": "pythonpath = src\n"},
                   {"tox.ini": "[pytest]\n\n[testenv]\npythonpath = src\nsetenv =\n    pythonpath = src\n"},
                   {"setup.cfg": "[tool:pytest]\n\n[other]\npythonpath = src\n"},
                   {"pytest.ini": "[pytest]\n", "setup.py": "pythonpath = 'src'\n",
                    "requirements.txt": "pythonpath = src\n", "requirements-dev.txt": "pythonpath = src\n"})
        for config in configs:
            with self.subTest(config=config):
                proposal, _ = propose({**config, "tests/test_a.py": FUNCTION})
                self.assertEqual(reason(proposal), DECLARED)
                self.assertIn(f"-o junit_family=xunit2 {SRC} --junitxml=build/tests.xml tests", proposal["commands"][0])

    def test_a_shadowed_configuration_cannot_remove_the_src_option(self):
        for first, text, later in (("pytest.ini", "", "tox.ini"),
                                   ("pyproject.toml", "[tool.pytest.ini_options]", "setup.cfg"),
                                   ("tox.ini", "[pytest]", "setup.cfg")):
            with self.subTest(first=first):
                proposal, reads = propose({later: "[pytest]\npythonpath = lib", first: text, "tests/test_a.py": NO_CODE})
                self.assertIn(SRC, proposal["commands"][0])
                self.assertEqual(reads, [first])

    def test_defaults_outside_the_pytest_section_do_not_set_the_import_path(self):
        proposal, _ = propose({"tox.ini": "[DEFAULT]\npythonpath = lib\n[pytest]", "tests/test_a.py": NO_CODE})
        self.assertIn(SRC, proposal["commands"][0])

    def test_without_a_src_folder_no_pythonpath_is_added(self):
        proposal, _ = propose({"pytest.ini": "[pytest]\n", "tests/test_a.py": FUNCTION}, source="lib/words.py")
        self.assertNotIn("pythonpath", proposal["commands"][0])

    def test_the_build_files_stay_working_files(self):
        self.assertEqual(plugin.BUILD_FILES, ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", "setup.py",
                                              "requirements.txt", "requirements-dev.txt", "pytest.toml"))


if __name__ == "__main__":
    unittest.main()
