"""The contract of the shared Python adapter: unittest and pytest describe a project, and the adapter writes the
settings both share. The projects are synthetic and no command runs."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import technologies
from verrun.proposal_common import header
from verrun.technologies import _python_adapter, pytest, python
from verrun.technologies._python_adapter import PythonProject, propose

UNITTEST = "import unittest\n\n\nclass RateTest(unittest.TestCase):\n    pass\n"
SHARED = {"README.md": "# shop\n", ".gitignore": "build/\n", "pyproject.toml": "", "src/rate.py": "RATE = 1\n"}
CLASSIFICATION = {"source_extensions": [".py"], "production_directories": ["src"], "test_directories": ["tests"],
                  "documentation_extensions": [".md"], "documentation_files": ["README.md"],
                  "documentation_directories": []}


class PythonAdapterContractTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def recognise(self, plugin, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return plugin.recognise(self.root, sorted(files), files.get, "shop", set(files))

    def settings(self, found):
        """The parsed settings, after the checks every proposal shares."""
        self.assertEqual(list(found), ["shape", "text", "evidence", "commands"])
        self.assertTrue(found["text"].startswith("\n".join(header("shop")) + "\n[quality]\n"))
        data = tomllib.loads(found["text"])
        self.assertEqual(list(data), ["schema_version", "project", "quality", "workspace", "classification"])
        self.assertEqual(data["quality"]["diff"], ["git", "diff", "--check"])
        (check,) = data["quality"]["checks"]
        self.assertEqual(found["commands"], [" ".join(check["argv"])])
        self.assertEqual(check["reports"], {"tests": "build/tests.xml"})
        self.assertEqual(data["quality"]["red"]["reports"], "build/red.xml")
        self.assertEqual(data["classification"], CLASSIFICATION)
        return data

    def test_unittest_describes_the_engine_runner(self):
        found = self.recognise(python, {**SHARED, "tests/test_rate.py": UNITTEST, "tests/test_more.py": UNITTEST})
        data = self.settings(found)
        runner = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output"]
        self.assertEqual(found["shape"], "a Python project tested with unittest")
        self.assertEqual(data["quality"]["build_directories"], ["build", "__pycache__"])
        self.assertEqual(data["quality"]["red"], {
            "argv": [*runner, "build/red.xml", "{test_file}"], "reports": "build/red.xml",
            "failure_types": ["AssertionError"], "suite": "the name of the test file without .py",
            "assertion": "a unittest assert method", "example": 'self.assertEqual(0, count, "{marker} reason")'})
        self.assertEqual(data["quality"]["checks"][0]["name"], "UNITTEST")
        self.assertEqual(data["quality"]["checks"][0]["argv"], [*runner, "build/tests.xml", "--discover", "tests"])
        self.assertEqual(data["workspace"], {"files": ["README.md", "pyproject.toml", ".gitignore"],
                                             "prefixes": ["src/", "tests/"]})
        self.assertEqual(found["evidence"], [
            "2 test files in tests/: unittest is used in tests/test_more.py",
            "Python source in src/: imported with --path src",
            "the engine's own unittest runner writes the JUnit XML reports to build/, which Git must ignore",
            python.PARALLEL_EVIDENCE])
        lines = found["text"].splitlines()
        name = lines.index('name = "UNITTEST"')
        self.assertEqual(lines[name + 1:name + 1 + len(python.PARALLEL_COMMENT)], python.PARALLEL_COMMENT)

    def test_pytest_describes_the_project_runner(self):
        found = self.recognise(pytest, {**SHARED, "tests/test_rate.py": "import pytest\n"})
        data = self.settings(found)
        runner = ["python3", "-B", "-m", "pytest", "-o", "junit_family=xunit2", "-o", "pythonpath=src"]
        self.assertEqual(found["shape"], "a Python project tested with pytest")
        self.assertEqual(data["quality"]["build_directories"], ["build", "__pycache__", ".pytest_cache"])
        self.assertEqual(data["quality"]["red"], {
            "argv": [*runner, "--junitxml=build/red.xml", "{test_file}"], "reports": "build/red.xml",
            "selector_kind": "file_path", "suite": "the exact repository-relative test file",
            "assertion": "a Python assert statement", "example": 'assert actual == expected, "{marker} reason"'})
        self.assertEqual(data["quality"]["checks"][0]["name"], "PYTEST")
        self.assertEqual(data["quality"]["checks"][0]["argv"], [*runner, "--junitxml=build/tests.xml", "tests"])
        self.assertEqual(data["workspace"], {"files": ["README.md", ".gitignore", "pyproject.toml"],
                                             "prefixes": ["src/", "tests/"]})
        self.assertEqual(found["evidence"], [
            "pytest is declared or imported by the project · 1 test files in tests/",
            "The project's pytest process writes xunit2 reports; configured plugins remain enabled."])
        self.assertNotIn("#", found["text"].split("[quality]")[1])

    def test_refusals_stay_with_the_plugins(self):
        self.assertEqual(self.recognise(python, {"test_rate.py": UNITTEST}),
                         "its Python tests are not in one folder at the top of the repository")
        self.assertEqual(self.recognise(pytest, {"pytest.ini": "", "test_rate.py": ""}),
                         "its pytest tests are not in one folder at the top of the repository")
        self.assertIsNone(self.recognise(python, {"src/rate.py": ""}))
        self.assertIsNone(self.recognise(pytest, {"src/rate.py": ""}))

    def test_a_description_decides_the_optional_keys_and_the_command(self):
        (self.root / "setup.py").write_text("")
        (self.root / "README.md").write_text("")
        found = propose(PythonProject(
            runner="nose", root=self.root, name="shop", folder="checks", production=("app", "checks"),
            workspace_files=("setup.py", "tox.ini", "README.md"), build_directories=("out",),
            red=["nose", "{test_file}"], green=["nose", "all the tests"], suite="a suite", assertion="an assertion",
            example='fail("{marker}")', check_comment=("# a note",), evidence=("seen",)))
        data = tomllib.loads(found["text"])
        self.assertEqual(data["quality"], {
            "diff": ["git", "diff", "--check"], "build_directories": ["out"],
            "red": {"argv": ["nose", "{test_file}"], "reports": "build/red.xml", "suite": "a suite",
                    "assertion": "an assertion", "example": 'fail("{marker}")'},
            "checks": [{"name": "NOSE", "argv": ["nose", "all the tests"], "reports": {"tests": "build/tests.xml"}}]})
        self.assertEqual(data["workspace"], {"files": ["setup.py", "README.md"], "prefixes": ["app/", "checks/"]})
        self.assertEqual(data["classification"]["production_directories"], ["app", "checks"])
        self.assertEqual(data["classification"]["test_directories"], ["checks"])
        self.assertIn('name = "NOSE"\n# a note\nargv = ', found["text"])
        self.assertEqual((found["shape"], found["evidence"], found["commands"]),
                         ("a Python project tested with nose", ["seen"], ["nose all the tests"]))

    def test_the_adapter_is_a_helper_and_the_plugins_render_no_settings(self):
        technologies.check_source(Path(_python_adapter.__file__))
        self.assertFalse(hasattr(_python_adapter, "recognise"))
        for plugin in (python, pytest):
            for name in ("header", "array", "existing", "classification"):
                self.assertFalse(hasattr(plugin, name), f"{plugin.__name__} still imports {name}")


if __name__ == "__main__":
    unittest.main()
