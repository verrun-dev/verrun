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


class NativeContractTest(unittest.TestCase):
    """A RED must fail in an approved source and pass under the same identity in GREEN."""

    formats = {"junit": "xml", "go_json": "json", "trx": "trx"}

    def payload(self, fmt, *, status="failure", wrong=False, corrupt=False):
        owner = "Other" if wrong else "Calc"
        if fmt == "go_json":
            import json
            events = [("start", ""), ("run", "Test1"), ("pass", "Test1"), ("run", "Test2")]
            action = {"failure": "fail", "passed": "pass", "skipped": "skip"}[status]
            events.extend([("output", "Test2"), (action, "Test2"), ("fail" if action == "fail" else "pass", "")])
            return "".join(json.dumps({"Action": op, "Package": "demo/pkg", **({"Test": name} if name else {}),
                                       **({"Output": f"    {owner}_test.go:15: [regression]"} if op == "output" else {})})
                           + "\n" for op, name in (events[:-1] if corrupt else events))
        failed = int(status == "failure")
        skipped = int(status == "skipped")
        total = 3 if corrupt else 2
        if fmt == "trx":
            outcome = {"failure": "Failed", "passed": "Passed", "skipped": "NotExecuted"}[status]
            info = "<Output><ErrorInfo><Message>[regression]</Message></ErrorInfo></Output>" if failed else ""
            return (f'<TestRun><Results><UnitTestResult testName="pkg.{owner}.Test1" outcome="Passed"/>'
                    f'<UnitTestResult testName="pkg.{owner}.Test2" outcome="{outcome}">{info}</UnitTestResult>'
                    f'</Results><ResultSummary outcome="{"Failed" if failed else "Completed"}">'
                    f'<Counters total="{total}" executed="{2-skipped}" passed="{2-skipped-failed}" failed="{failed}"/>'
                    '</ResultSummary></TestRun>')
        message = '<failure message="[regression]"/>' if failed else '<skipped/>' if skipped else ""
        return (f'<testsuite name="parent" tests="{total}" errors="0" failures="{failed}">'
                f'<testsuite name="Test" tests="2" errors="0" failures="{failed}">'
                f'<testcase classname="pkg.{owner}" name="Test1"/>'
                f'<testcase classname="pkg.{owner}" name="Test2">{message}</testcase></testsuite></testsuite>')

    def run_case(self, root, fmt, **kwargs):
        from unittest.mock import patch
        from verrun.core import quality_checks

        path = "build/tests." + self.formats[fmt]
        keys = {"report_format": fmt, "argv": ["runner"]}
        source = "pkg/Calc.cs"
        rule = {"reports": path, "selector_kind": "file_path"}
        if fmt == "go_json":
            source = "pkg/Calc_test.go"
            keys["report_stdout"] = path
            rule["source_prefix"] = "demo"
        check = {"name": "RUNNER", "reports": {"tests": path}, **keys}
        options = {"red": {**rule, **keys}, "checks": [check], "build_directories": ["build"]}
        quality_checks(options)
        quality = Quality({"quality": options})
        task = {"test_files": [source], "red_suite": source, "red_marker": "[regression]"}
        evidence = root / "evidence"

        def process(argv, cwd, evidence, name, *args, red=False):
            output = self.payload(fmt, **(kwargs if red else {"status": "passed"}))
            if fmt != "go_json":
                (root / "build").mkdir(exist_ok=True)
                (root / path).write_text(output)
            return ProcessResult(argv, 1 if red else 0, 0, output, ""), {"gate": name, "exit_code": int(red)}

        with patch.object(quality, "process", process):
            result = quality.red(task, root, evidence)[0]
            if result["passed"]:
                green = quality.check(check, root, evidence, None)
                self.assertEqual((green["passed"], green["tests"]), (True, 2))
                self.assertIn((result["red_tests"][0], "passed"), quality.ran["RUNNER"])
                self.assertEqual((root / path).read_text(), self.payload(fmt, status="passed"))
            return result["passed"]

    def test_nested_xml_ndjson_and_trx_same_proof(self):
        for fmt in self.formats:
            with self.subTest(fmt=fmt), TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.assertTrue(self.run_case(root, fmt))
                self.assertFalse(self.run_case(root, fmt, wrong=True))
                self.assertFalse(self.run_case(root, fmt, status="passed"))
                self.assertFalse(self.run_case(root, fmt, status="skipped"))
                with self.assertRaises(Blocked):
                    self.run_case(root, fmt, corrupt=True)

    def test_reject_misconfigured_or_unowned_stdout(self):
        from verrun.core import quality_checks
        base = {"argv": ["runner"], "reports": "build/tests.json", "report_format": "go_json"}
        check = {**base, "name": "RUNNER", "reports": {"tests": base["reports"]}}
        for other in ({"report_format": "other"}, {"report_format": 5}, {"report_format": "trx"},
                      {"report_stdout": "tests.json"}, {"report_stdout": "build/*.json"},
                      {"report_stdout": "build/../outside.json"}, {"report_stdout": "build/else.json"}):
            for place in ("red", "checks"):
                with self.subTest(place=place, other=other), self.assertRaises(Blocked):
                    quality_checks({"red": {**base, **(other if place == "red" else {})},
                                    "checks": [{**check, **(other if place == "checks" else {})}],
                                    "build_directories": ["build"]})

    def test_symlink_created_by_command_cannot_redirect_stdout(self):
        from unittest.mock import patch
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = "build/tests.json"
            quality = Quality({"quality": {"build_directories": ["build"]}})
            check = {"name": "GO", "reports": {"tests": path}, "report_format": "go_json",
                     "report_stdout": path, "argv": ["runner"]}
            (root / "unapproved").mkdir()

            def process(*args):
                (root / "build").symlink_to(root / "unapproved")
                return ProcessResult([], 0, 0, self.payload("go_json"), ""), {}

            with patch.object(quality, "process", process), self.assertRaisesRegex(Blocked, "link"):
                quality.check(check, root, root / "logs", None)
            self.assertEqual(list((root / "unapproved").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
