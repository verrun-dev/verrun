"""All supported report producers use the same strict contract, without executing a build."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked
from verrun.providers import ProcessResult
from verrun.quality import Quality, expected_red
from verrun.technologies.pytest import recognise

PRODUCERS = {
    "maven": ("target/surefire-reports/TEST-C.xml", "shop.C", "shop.C", None, "jvm_class",
              "src/test/java/shop/C.java", "shop.C"),
    "gradle": ("build/test-results/test/TEST-C.xml", "shop.C", "shop.C", None, "jvm_class",
               "src/test/kotlin/shop/C.kt", "shop.C"),
    "unittest": ("build/tests.xml", "test_calc", "test_calc", "tests/test_calc.py::C.test_case", "python_module",
                 "tests/test_calc.py", "test_calc"),
    "pytest": ("build/tests.xml", "pytest", "tests.test_calc.C", None, "file_path",
               "tests/test_calc.py", "tests/test_calc.py"),
}


def report(producer, count, observed, outcome="", error_count=0, skip_count=0, fail_count=0, wrong=False):
    _, suite, owner, origin, *_ = PRODUCERS[producer]
    if wrong:
        owner, suite, origin = "another.Test", "another.Test", None
    extra = f' origin="{origin}"' if origin else ""
    cases = "".join(f'<testcase classname="{owner}" name="test_case{index}"{extra}>{outcome if index == 0 else ""}</testcase>'
                    for index in range(observed))
    xml = (f'<testsuite name="{suite}" tests="{count}" errors="{error_count}" failures="{fail_count}" '
           f'skipped="{skip_count}">{cases}</testsuite>')
    return f"<testsuites>{xml}</testsuites>" if producer in {"unittest", "pytest"} else xml


class ContractTest(unittest.TestCase):
    def collect(self, producer, xml):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            name, _, _, _, kind, test_file, selector = PRODUCERS[producer]
            source = root / name
            source.parent.mkdir(parents=True)
            source.write_text(xml)
            rule = {"selector_kind": kind}
            quality = Quality({"quality": {"build_directories": ["target", "build"], "red": rule}})
            counts, failures = quality.collect(root, name, root / "evidence", "group")
            task = {"red_suite": selector, "red_selector_kind": kind, "red_marker": "[regression]", "test_files": [test_file]}
            result = ProcessResult([], 1, 0, "", "")
            return counts, failures, expected_red(result, counts, failures, task, rule)

    def test_same_report_invariants_across_every_producer(self):
        for producer in PRODUCERS:
            with self.subTest(producer=producer):
                with self.assertRaises(Blocked):
                    self.collect(producer, report(producer, 26, 25))
                with self.assertRaises(Blocked):
                    self.collect(producer, report(producer, 22, 22, "<skipped/>"))
                counts, _, red = self.collect(producer, report(producer, 22, 22))
                self.assertEqual(counts, dict(tests=22, failures=0, errors=0, skipped=0))
                self.assertFalse(red)
                counts, _, red = self.collect(producer, report(producer, 2, 2, '<error type="TeardownError"/>', error_count=1))
                self.assertEqual(counts["errors"], 1)
                self.assertFalse(red)
                outcome = '<failure type="AssertionError" message="[regression] expected"/>'
                self.assertTrue(self.collect(producer, report(producer, 2, 2, outcome, fail_count=1))[2])
                self.assertFalse(self.collect(producer, report(producer, 2, 2, outcome, fail_count=1, wrong=True))[2])
                duplicate = report(producer, 2, 2).replace("test_case1", "test_case0")
                self.assertEqual(self.collect(producer, duplicate)[0]["tests"], 2)
                duplicate_red = duplicate.replace("</testcase>", outcome + "</testcase>").replace('failures="0"', 'failures="2"')
                self.assertFalse(self.collect(producer, duplicate_red)[2])

    def test_pytest_proposal_does_not_disable_project_plugins(self):
        files = {"src/calc.py": "", "tests/test_calc.py": "import pytest\n"}
        proposal = recognise(Path("."), files, files.get, "demo", files)
        self.assertIn("junit_family=xunit2", proposal["text"])
        self.assertIn('selector_kind = "file_path"', proposal["text"])
        self.assertNotIn("PYTEST_DISABLE_PLUGIN_AUTOLOAD", proposal["text"])
        self.assertNotIn("no:all", proposal["text"])


if __name__ == "__main__":
    unittest.main()
