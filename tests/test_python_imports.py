"""The unittest and the pytest proposal read the imports of one test file the same way, from parsed code only."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import pytest as pytest_plugin
from verrun.technologies import python as unittest_plugin

USES_PYTEST = "its tests use pytest and need a pytest configuration"
NO_RUNNER = "its Python tests show no unittest runner or test case"
IMPORTED = ("import pytest\n", "import os, pytest\n", "import pytest.mark as m\n", "from pytest.mark import skip\n",
            "def helper():\n    from pytest import raises\n")
NOT_IMPORTED = ('"""Example:\n\nimport pytest\n"""\n', "# import pytest\nVALUE = 1\n", "from . import pytest\n",
                "from .pytest import fixture\n", "import pytest_mock\n", "import pytest\ndef broken(:\n", "")


def both(text):
    """What each plugin says about a project whose only test file holds text, and how often each read it."""
    names, reads = ["src/app.py", "tests/test_a.py"], []
    def read(name):
        reads.append(name)
        return text

    with tempfile.TemporaryDirectory() as root:
        found = [plugin.recognise(Path(root), names, read, "demo", set(names))
                 for plugin in (unittest_plugin, pytest_plugin)]
    return (*found, reads)


class PythonImportsTest(unittest.TestCase):
    def test_both_plugins_agree_on_what_imports_pytest(self):
        for text in IMPORTED + NOT_IMPORTED:
            with self.subTest(text=text):
                for_unittest, for_pytest, reads = both(text)
                self.assertEqual(USES_PYTEST if text in IMPORTED else NO_RUNNER, for_unittest)
                self.assertEqual(text in IMPORTED, isinstance(for_pytest, dict), for_pytest)
                self.assertEqual(["tests/test_a.py"] * 2, reads)

    def test_unittest_keeps_its_own_exact_rule(self):
        self.assertIsInstance(both("import os, unittest\n")[0], dict)
        for text in ('"""import unittest"""\n', "import unittest.mock\n", "from unittest import mock\n"):
            with self.subTest(text=text):
                self.assertEqual((NO_RUNNER, None), both(text)[:2])


if __name__ == "__main__":
    unittest.main()
