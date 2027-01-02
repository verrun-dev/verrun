"""Generate and validate real settings for existing projects without running pytest or importing their code."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import proposal
from verrun.core import Blocked, load_config, selected
from verrun.intake import validate_scope
from verrun.quality import red_command
from verrun.source_reading import readable
from verrun.technologies import pytest

SOURCE = "def divide(a, b):\n    return a / b\n"
TEST = "from calc import divide\n\ndef test_divide():\n    assert divide(6, 2) == 3\n"


class FlatPytestTest(unittest.TestCase):
    def write(self, files):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def settings(self, files):
        self.write(files)
        names = sorted(name for name in files if readable(name))
        found = proposal.propose_all(self.root, names, files.get, set(files))
        self.assertIsInstance(found, list, found)
        item, = found
        path = self.root / "verrun.toml"
        path.write_text(item["text"])
        return load_config(path, include_local=False)

    def test_exact_inputs_and_red_selector_for_existing_layouts(self):
        for source, tests in (
            ("calc.py", ["test_calc.py"]), ("calc.py", ["calc_test.py"]),
            ("calc.py", ["tests/test_calc.py"]), ("calc/__init__.py", ["test_calc.py"]),
            ("src/calc/__init__.py", ["test_calc.py"]), ("calc.py", ["test_calc.py", "tests/test_more.py"]),
            ("src/calc/__init__.py", ["tests/test_calc.py"]), ("calc/__init__.py", ["tests/test_calc.py"]),
        ):
            with self.subTest(source=source, tests=tests):
                files = {source: SOURCE, **dict.fromkeys(tests, TEST)}
                cfg = self.settings(files)
                self.assertCountEqual(cfg["workspace"]["files"], [path for path in files if "/" not in path])
                self.assertCountEqual(cfg["workspace"]["prefixes"],
                                      {path.split("/")[0] + "/" for path in files if "/" in path})
                self.assertTrue(all(selected(cfg, path) for path in files))
                self.assertFalse(selected(cfg, "unrelated.py"))
                self.assertTrue(cfg["file_rules"].writable_production(source))
                self.assertFalse(cfg["file_rules"].writable_test(source))
                red = cfg["quality"]["red"]
                self.assertEqual(red["selector_kind"], "file_path")
                green, = cfg["quality"]["checks"]
                self.assertEqual(green["name"], "PYTEST")
                self.assertIn("--junitxml=build/tests.xml", green["argv"])
                for test in tests:
                    self.assertTrue(cfg["file_rules"].writable_test(test))
                    self.assertFalse(cfg["file_rules"].writable_production(test))
                    detail = {"paths": [], "test_files": tests, "implementation_files": [source],
                              "verification": "red", "red_suite": test}
                    validate_scope(self.root, cfg, detail)
                    argv, report = red_command(detail, red)
                    self.assertEqual((argv[-1], report), (test, "build/red.xml"))
                    with self.assertRaises(Blocked):
                        validate_scope(self.root, cfg, dict(detail, red_suite=Path(test).stem))
                    self.assertTrue({".", test, str(Path(test).parent)}.intersection(green["argv"]), green)

    def test_root_modules_and_root_tests_can_supplement_a_src_project(self):
        for extra in ("test_top.py", "top.py"):
            with self.subTest(extra=extra):
                cfg = self.settings({"src/words.py": SOURCE, "tests/test_a.py": TEST,
                                     extra: TEST if extra.startswith("test_") else ""})
                self.assertTrue(selected(cfg, extra))
                self.assertTrue(selected(cfg, "src/words.py"))
                self.assertTrue(selected(cfg, "tests/test_a.py"))
                self.assertEqual(cfg["file_rules"].writable_test(extra), extra.startswith("test_"))

    def test_support_and_private_inputs_are_not_production(self):
        cfg = self.settings({"calc.py": SOURCE, "test_calc.py": TEST, ".env": "PRIVATE=1\n",
                             "setup.py": "raise AssertionError('setup ran')\n",
                             "conftest.py": "raise AssertionError('pytest ran')\n"})
        self.assertTrue(selected(cfg, "conftest.py"))
        self.assertNotIn(".env", cfg["workspace"]["files"])
        self.assertEqual(cfg["file_rules"].production_files, ("calc.py",))
        for name in ("setup.py", "conftest.py"):
            self.assertFalse(cfg["file_rules"].writable_production(name))

    def test_packaged_test_names_and_legitimate_fixtures_remain_distinct(self):
        fixtures = "from pytest import fixture as value\n\n@value()\ndef test_data(): return 7\n"
        cfg = self.settings({"calc.py": SOURCE, "test_calc.py": fixtures + TEST,
                             "tests/__init__.py": "", "tests/test_calc.py": TEST, "tests/conftest.py": fixtures})
        self.assertFalse(cfg["file_rules"].writable_production("tests/conftest.py"))
        for test in ("test_calc.py", "tests/test_calc.py"):
            self.assertTrue(selected(cfg, test))
            self.assertTrue(cfg["file_rules"].writable_test(test))

    def test_root_discovery_rejects_ambiguous_owners_and_uncollected_tests(self):
        flat = {"calc.py": SOURCE, "test_calc.py": TEST}
        cases = [
            {"test_calc.py": TEST, "tests/conftest.py": ""},
            {**flat, "pkg/conftest.py": ""},
            {**flat, "tests/test_calc.py": TEST},
            {**flat, "tests/unit/test_calc.py": TEST, "tests/__init__.py": ""},
            {**flat, "test_more.py": TEST + "test_divide.__test__ = False\n"},
            {**flat, "test_more.py": "import pytest\n@pytest.fixture\ndef test_data(): return 7\n"},
            {**flat, "test_more.py": "from pytest import fixture as value\n@value()\ndef test_data(): return 7\n"},
        ]
        for files in cases:
            with self.subTest(files=files):
                self.write(files)
                result = pytest.recognise(self.root, sorted(files), files.get, "calc", set(files))
                self.assertIsInstance(result, str, result)

    def test_root_files_cannot_disappear_from_the_proposed_workspace(self):
        flat = {"calc.py": SOURCE, "test_calc.py": TEST}
        for name in flat:
            with self.subTest(name=name):
                self.write(flat)
                path = self.root / name
                path.unlink()
                self.assertIsInstance(pytest.recognise(self.root, sorted(flat), flat.get, "calc", set(flat)), str)
                path.symlink_to("test_calc.py" if name == "calc.py" else "calc.py")
                self.assertIsInstance(pytest.recognise(self.root, sorted(flat), flat.get, "calc", set(flat)), str)

    def test_no_inference_that_can_lose_tests_or_misclassify_sources(self):
        flat = {"calc.py": SOURCE, "test_calc.py": TEST}
        cases = (
            ({**flat, "pytest.ini": "[pytest]\npython_files = spec_*.py\n"}, set()),
            ({**flat, "test_data.py": "INDEX = 3"}, set()),
            ({**flat, "test_more.py": "__test__ = False\n" + TEST}, set()),
            ({**flat, "pytest.py": ""}, set()),
            ({**flat, "tests/test_more.py": TEST, "tests/conftest.py": 'collect_ignore=["test_more.py"]'}, set()),
            (flat, {"test_hidden.py"}),
            (flat, {"tests/hidden_test.py"}),
            (flat, {"build/tests.xml"}),
            (flat, {"pytest.ini"}),
            (flat, {".pytest.ini"}),
            (flat, {".pytest.toml"}),
            ({**flat, "pytest.ini": "[pytest\n"}, set()),
            ({**flat, "pyproject.toml": "[tool.pytest\n"}, set()),
            ({**flat, "pytest.toml": "[pytest]\n\n[... cut at 400 bytes]"}, set()),
            ({**flat, "test_class.py": "class TestOwner:\n    def __init__(self): pass\n    def test_ok(self): pass\n"}, set()),
            ({"src/calc/__init__.py": SOURCE, "src/calc/test_data.py": SOURCE, "test_calc.py": TEST}, set()),
            ({"scripts/calc.py": SOURCE, "test_calc.py": TEST, "pom.xml": "<project/>",
              "src/main/java/App.java": "class App {}"}, set()),
        )
        for files, hidden in cases:
            with self.subTest(names=sorted(files), hidden=hidden):
                self.write(files)
                result = pytest.recognise(self.root, sorted(files), files.get, "calc", set(files) | hidden)
                self.assertIsInstance(result, str, result)
                self.assertTrue(result.strip())


if __name__ == "__main__":
    unittest.main()
