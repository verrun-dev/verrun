"""Where the Python proposals look for tests: a real test folder at the top, plus modules in src/ that only carry
a test-like name. The projects are synthetic and no command runs."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import pytest, python

REAL = {
    python: "import unittest\n\n\nclass RateTest(unittest.TestCase):\n    def test_rate(self):\n"
            "        self.assertEqual(1, 1)\n",
    pytest: "import pytest\n\n\ndef test_rate():\n    assert True\n",
}
PRODUCTION = '''"""Sample rows for the shop. The tests for this module live in the top-level test folder."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Sample:
    name: str
    rate: int


def total(rows):
    return sum(row.rate for row in rows)
'''
# The content of one file in src/ that may be a test, or cannot be shown to be an ordinary module. None is unreadable.
AMBIGUOUS = {
    "unittest test case": REAL[python],
    "test function": "def test_rate():\n    assert True\n",
    "test method in a plain class": "class TestRate:\n    def test_rate(self):\n        assert True\n",
    "async test": "async def test_rate():\n    assert True\n",
    "subclass through a module alias": "import unittest as ut\n\n\nclass Rate(ut.TestCase):\n    pass\n",
    "subclass through a name alias": "from unittest import TestCase as Base\n\n\nclass Rate(Base):\n    pass\n",
    "load_tests": "def load_tests(loader, tests, pattern):\n    return tests\n",
    "pytest import": "import pytest\n\nRATE = 1\n",
    "test added through globals": 'globals()["test_rate"] = lambda: None\n',
    "test made by exec": 'exec("def test_rate():\\n    assert True\\n")\n',
    "unreadable": None,
    "truncated": PRODUCTION[:PRODUCTION.index("row.rate")],
    "valid prefix cut off": PRODUCTION + "\n[... cut at 16384 bytes]",
    "wildcard": PRODUCTION + "from other import *\n",
    "registration in default": PRODUCTION + "def helper(x=register()): pass\n",
    "registration in class": PRODUCTION + "class Group:\n    register()\n",
    "dynamic loop": PRODUCTION + "for name in names:\n    register(name)\n",
    "aliased hook": PRODUCTION + "from os import getcwd as load_tests\n",
    "broken": "def total(rows:\n    return 1\n",
}
PLUGINS = {"unittest": python, "pytest": pytest}


def deviant_names(plugin):
    return ("test_data.py", "data_test.py") if plugin is pytest else ("test_data.py",)


class PythonTestLayoutTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.count = 0

    def recognise(self, plugin, folder, extra):
        """A project with one real test in folder/, one module in src/ and the extra files, each in a root of its own."""
        files = {"README.md": "# shop\n", ".gitignore": "build/\n", "pyproject.toml": "",
                 "src/shop/__init__.py": "", "src/shop/rate.py": "RATE = 1\n",
                 f"{folder}/test_rate.py": REAL[plugin], **extra}
        self.count += 1
        root = self.base / str(self.count)
        for name, text in files.items():
            if text is not None:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        return plugin.recognise(root, sorted(files), files.get, "shop", set(files))

    def cases(self):
        for label, plugin in PLUGINS.items():
            for folder in ("tests", "test"):
                yield label, plugin, folder

    def accepted(self, plugin, folder, found):
        """The checks of an accepted proposal: the classification and the commands name the real test folder only."""
        self.assertIsInstance(found, dict, found)
        data = tomllib.loads(found["text"])
        self.assertEqual(data["classification"]["test_directories"], [folder])
        self.assertEqual(data["classification"]["production_directories"], ["src"])
        self.assertEqual(data["workspace"]["prefixes"], ["src/", folder + "/"])
        (check,) = data["quality"]["checks"]
        green = check["argv"]
        self.assertEqual(found["commands"], [" ".join(green)])
        self.assertEqual(green[-1], folder)
        if plugin is python:
            self.assertEqual(green[-2], "--discover")
            self.assertEqual(green[green.index("--path") + 1], "src")
        self.assertFalse([part for part in green if part.startswith("src/")], green)
        self.assertIn("{test_file}", data["quality"]["red"]["argv"])
        return data

    def refused(self, found):
        self.assertIsInstance(found, str, found)
        self.assertTrue(found.strip())

    def test_a_real_test_folder_alone_is_accepted(self):
        for label, plugin, folder in self.cases():
            with self.subTest(runner=label, folder=folder):
                self.accepted(plugin, folder, self.recognise(plugin, folder, {}))

    def test_a_production_module_with_a_test_name_in_src_is_accepted_and_named_in_the_evidence(self):
        for label, plugin, folder in self.cases():
            for name in deviant_names(plugin):
                path = f"src/shop/{name}"
                with self.subTest(runner=label, folder=folder, module=path):
                    found = self.recognise(plugin, folder, {path: PRODUCTION})
                    self.accepted(plugin, folder, found)
                    self.assertIn(path, "\n".join(found["evidence"]))

    def test_several_production_modules_with_test_names_are_accepted_together(self):
        for label, plugin, folder in self.cases():
            with self.subTest(runner=label, folder=folder):
                extra = {f"src/shop/{name}": PRODUCTION for name in deviant_names(plugin)}
                extra["src/shop/test_more.py"] = PRODUCTION
                self.accepted(plugin, folder, self.recognise(plugin, folder, extra))

    def test_an_ambiguous_file_in_src_is_still_refused(self):
        for label, plugin, folder in self.cases():
            for name in deviant_names(plugin):
                for kind, text in AMBIGUOUS.items():
                    with self.subTest(runner=label, folder=folder, name=name, kind=kind):
                        self.refused(self.recognise(plugin, folder, {f"src/shop/{name}": text}))

    def test_a_test_name_in_a_nested_test_folder_or_another_top_folder_is_still_refused(self):
        places = ("src/shop/tests/test_data.py", "src/shop/test/test_data.py", "lib/test_data.py",
                  "app/shop/test_data.py", "test_data.py")
        for label, plugin, folder in self.cases():
            for place in places:
                with self.subTest(runner=label, folder=folder, place=place):
                    self.refused(self.recognise(plugin, folder, {place: PRODUCTION}))

    def test_one_real_test_among_several_production_modules_is_not_lost(self):
        for label, plugin, folder in self.cases():
            for real in ("test_aa.py", "test_mm.py", "test_zz.py"):
                with self.subTest(runner=label, folder=folder, real=real):
                    extra = {f"src/shop/test_{name}.py": PRODUCTION for name in ("data", "kinds", "rows")}
                    extra[f"src/shop/{real}"] = REAL[plugin]
                    self.refused(self.recognise(plugin, folder, extra))

    def test_a_real_test_after_many_production_modules_is_not_lost(self):
        for label, plugin, folder in self.cases():
            with self.subTest(runner=label, folder=folder):
                extra = {f"src/shop/test_m{number:02}.py": PRODUCTION for number in range(24)}
                extra["src/shop/test_zz.py"] = REAL[plugin]
                self.refused(self.recognise(plugin, folder, extra))

    def test_source_budget_and_incomplete_inventory(self):
        for label, plugin in PLUGINS.items():
            for count, hidden in ((20, False), (21, False), (2, True)):
                with self.subTest(runner=label, count=count, hidden=hidden):
                    extra = {f"src/shop/test_{n}.py": PRODUCTION for n in range(count)}
                    files = {"tests/test_rate.py": REAL[plugin], **extra}
                    tracked = set(files)
                    if hidden:
                        tracked.add("src/shop/test_hidden.py")
                    reads = []

                    def read(name):
                        reads.append(name)
                        return files[name]

                    found = plugin.recognise(self.base, sorted(files), read, "shop", tracked)
                    if count == 20:
                        self.accepted(plugin, "tests", found)
                        self.assertCountEqual(reads, files)
                    else:
                        self.refused(found)
                        self.assertEqual(reads, [])

    def test_custom_pytest_collection_may_include_ordinary_functions(self):
        for setting in ({"pytest.ini": "[pytest]\npython_functions = total\n"},
                        {"pyproject.toml": '[tool.pytest]\npython_functions = ["total"]\n'}):
            with self.subTest(setting=setting):
                self.accepted(pytest, "tests", self.recognise(pytest, "tests", setting))
                self.refused(self.recognise(pytest, "tests", {"src/shop/test_rows.py": PRODUCTION, **setting}))


if __name__ == "__main__":
    unittest.main()
