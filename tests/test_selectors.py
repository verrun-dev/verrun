"""Characterisation and regression tests for pure test-selector and failure-ownership rules."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import quality, rules, test_selectors
from verrun.provider_contract import ProcessResult
from verrun.quality import (Quality, belongs, expected_red, failure_in_file, outside, own_test,
                            selected_failure, selector_file)


class SelectorCharacterisationTest(unittest.TestCase):
    def test_identical_filenames_across_modules_are_distinguished_by_module(self):
        shop = "shop/src/test/kotlin/a/CalcTest.kt"
        billing = "billing/src/test/kotlin/a/CalcTest.kt"
        prefix_trap = "sho/src/test/kotlin/a/CalcTest.kt"
        self.assertTrue(belongs("com.example.CalcTest", shop, module="shop"))
        self.assertTrue(belongs("com.example.CalcTest", shop, module="shop/"))
        self.assertFalse(belongs("com.example.CalcTest", billing, module="shop"))
        self.assertFalse(belongs("com.example.CalcTest", prefix_trap, module="shop"))
        self.assertTrue(belongs("com.example.CalcTest", shop, module=None))
        self.assertTrue(belongs("com.example.CalcTest", billing, module=""))
        self.assertFalse(belongs("no.verrun.demo.OrderTest", "demo.kt"))
        self.assertFalse(belongs("", shop))

    def test_nested_classes_with_dollar_match_only_their_outer_class(self):
        path = "shop/src/test/kotlin/com/example/shop/dsl/DslTest.kt"
        suite = "com.example.shop.dsl.DslTest"
        nested = f"{suite}$Inner$Deep"
        sibling = f"{suite}Helper$Inner"
        self.assertTrue(belongs(nested, path, module="shop"))
        self.assertFalse(belongs(sibling, path, module="shop"))
        failure = {"suite": "DslSuite", "class": nested, "module": "shop", "test": "deep"}
        other = {"suite": "DslSuite", "class": sibling, "module": "shop", "test": "helper"}
        self.assertTrue(failure_in_file(failure, path, "jvm_class"))
        self.assertFalse(failure_in_file(other, path, "jvm_class"))
        task = {"test_files": [path], "red_suite": suite}
        self.assertTrue(selected_failure(task, failure, "jvm_class"))
        self.assertFalse(selected_failure(task, other, "jvm_class"))

    def test_python_module_selector_and_ownership(self):
        root_path = "tests/test_calc.py"
        mod_path = "pkg/tests/test_calc.py"
        self.assertTrue(selector_file("tests.test_calc", root_path, "python_module"))
        self.assertTrue(selector_file("test_calc", root_path, "python_module"))
        self.assertFalse(selector_file("tests.other_calc", root_path, "python_module"))
        self.assertTrue(failure_in_file({"suite": "tests.test_calc.CalcTest"}, root_path, "python_module"))
        self.assertTrue(failure_in_file({"suite": "test_calc"}, root_path, "python_module"))
        self.assertTrue(failure_in_file({"module": "pkg", "class": "tests.test_calc.CalcTest"},
                                        mod_path, "python_module"))
        self.assertFalse(failure_in_file({"module": "other", "class": "tests.test_calc.CalcTest"},
                                         mod_path, "python_module"))

    def test_file_path_selector_prefers_origin_within_module(self):
        path = "src/calc.test.ts"
        mod_path = "web/src/calc.test.ts"
        self.assertTrue(selector_file(path, path, "file_path"))
        self.assertFalse(selector_file("src/other.test.ts", path, "file_path"))
        self.assertTrue(failure_in_file({"origin": "src/calc.test.ts::adds numbers"}, path, "file_path"))
        self.assertFalse(failure_in_file({"origin": "src/other.test.ts::adds numbers"}, path, "file_path"))
        self.assertTrue(failure_in_file({"module": "web", "origin": "src/calc.test.ts::adds"},
                                        mod_path, "file_path"))
        self.assertFalse(failure_in_file({"module": "api", "origin": "src/calc.test.ts::adds"},
                                         mod_path, "file_path"))

    def test_ambiguous_or_unmatched_red_suite_never_selects_a_failure(self):
        first = "a/src/test/java/p/CalcTest.java"
        second = "b/src/test/java/p/CalcTest.java"
        failure = {"suite": "p.CalcTest", "class": "p.CalcTest", "module": "a", "test": "adds"}
        ambiguous = {"test_files": [first, second], "red_suite": "p.CalcTest"}
        unmatched = {"test_files": [first], "red_suite": "p.MissingTest"}
        self.assertFalse(selected_failure(ambiguous, failure, "jvm_class"))
        self.assertFalse(selected_failure(unmatched, failure, "jvm_class"))

    def test_ownership_is_independent_of_selected_red_suite(self):
        first = "src/test/java/p/FirstTest.java"
        second = "src/test/java/p/SecondTest.java"
        other = "src/test/java/p/OtherTest.java"
        task = {"test_files": [first, second], "red_suite": "p.FirstTest", "red_selector_kind": "jvm_class"}
        in_second = {"suite": "p.SecondTest", "class": "p.SecondTest", "test": "works"}
        in_other = {"suite": "p.OtherTest", "class": "p.OtherTest", "test": "fails"}
        self.assertTrue(own_test(task, in_second))
        self.assertFalse(selected_failure(task, in_second, "jvm_class"))
        self.assertFalse(own_test(task, in_other))
        self.assertEqual(outside(task, [in_second, in_other]), [in_other])

    def test_legacy_red_rejects_identical_suite_from_wrong_module_and_preserves_unknown_module(self):
        shop = "shop/src/test/java/com/example/CalcTest.java"
        billing = "billing/src/test/java/com/example/CalcTest.java"
        suite = "com.example.CalcTest"
        marker = "[F001 regression]"
        rule = {"exit_code": 1}
        run = ProcessResult([], 1, 0, "", "")
        counts = {"tests": 2, "failures": 1, "errors": 0, "skipped": 0}
        task = {"test_files": [shop], "red_suite": suite, "red_marker": marker}

        from_shop = {"suite": suite, "test": "adds", "kind": "failure", "type": "AssertionError",
                     "message": f"{marker} expected 3", "module": "shop"}
        from_billing = {**from_shop, "module": "billing"}
        no_module = {k: v for k, v in from_shop.items() if k != "module"}
        empty_module = {**from_shop, "module": ""}

        self.assertTrue(selected_failure(task, from_shop, "legacy"))
        self.assertFalse(selected_failure(task, from_billing, "legacy"))
        self.assertTrue(selected_failure(task, no_module, "legacy"))
        self.assertTrue(selected_failure(task, empty_module, "legacy"))
        self.assertTrue(expected_red(run, counts, [from_shop], task, rule))
        self.assertFalse(expected_red(run, counts, [from_billing], task, rule))
        self.assertTrue(expected_red(run, counts, [no_module], task, rule))
        self.assertTrue(expected_red(run, counts, [empty_module], task, rule))

        legacy_no_files = {"red_suite": suite, "red_marker": marker}
        self.assertTrue(selected_failure(legacy_no_files, no_module, "legacy"))
        self.assertFalse(selected_failure(legacy_no_files, from_billing, "legacy"))
        self.assertFalse(expected_red(run, counts, [from_billing], legacy_no_files, rule))

        both_files = {"test_files": [shop, billing], "red_suite": suite, "red_marker": marker}
        self.assertFalse(selected_failure(both_files, from_shop, "legacy"))
        self.assertFalse(selected_failure(both_files, from_billing, "legacy"))

        xml = (f'<testsuite name="{suite}" tests="2" failures="1" errors="0" skipped="0">'
               '<testcase name="existing"/>'
               f'<testcase name="adds"><failure type="AssertionError" message="{marker} expected 3"/></testcase>'
               '</testsuite>')
        cfg = {
            "verrun": {"timeout_seconds": 30, "heartbeat_seconds": 10},
            "quality": {
                "build_directories": ["build"],
                "checks": [],
                "red": {"argv": ["fake-test", "{suite}"], "reports": "*/build/test-results/test/TEST-*.xml"},
            },
        }
        for report_module, expected in (("billing", False), ("shop", True)):
            with self.subTest(report_module=report_module), tempfile.TemporaryDirectory() as folder:
                work = Path(folder) / "work"
                evidence = Path(folder) / "evidence"
                work.mkdir()
                evidence.mkdir()
                report = work / report_module / "build/test-results/test" / f"TEST-{suite}.xml"

                def fake_run(argv, cwd, **kwargs):
                    report.parent.mkdir(parents=True, exist_ok=True)
                    report.write_text(xml, encoding="utf-8")
                    return ProcessResult(argv, 1, 0.01, "", "")

                with patch("verrun.quality.run_process", side_effect=fake_run), redirect_stdout(StringIO()):
                    record, = Quality(cfg).red(task, work, evidence)
                self.assertIs(record["passed"], expected)


class SelectorBoundaryTest(unittest.TestCase):
    def test_quality_reexports_exact_functions_from_test_selectors(self):
        for name in ("belongs", "selector_file", "failure_in_file", "own_test", "selected_failure", "outside"):
            with self.subTest(name=name):
                self.assertIs(getattr(quality, name), getattr(test_selectors, name))

    def test_test_selectors_is_in_guarded_sources_and_policy_hash(self):
        guarded = rules.guarded_sources()
        self.assertIn("test_selectors.py", guarded)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            copy = root / "verrun"
            shutil.copytree(rules.CONTROLLER, copy, ignore=shutil.ignore_patterns("__pycache__"))
            before_sources = rules.guarded_sources(copy)
            self.assertIn("test_selectors.py", before_sources)
            policy_obj = object.__new__(rules.Rules)
            policy_obj.root = root / "repo"
            policy_obj.root.mkdir()
            policy_obj.pipeline = "fast"
            policy_obj.task = {"id": "F001"}
            policy_obj.cfg = {
                "budget": {},
                "quality": {"checks": []},
                "workspace": {},
                "classification": {},
                "roles": {},
                "verrun": {"require_human_approval": True, "max_correction_iterations": 2},
                "pipelines": {"fast": {"workflow": "x", "independence": "provider", "assign": {}, "plan": False}},
            }
            with patch.object(rules, "CONTROLLER", copy):
                before_hash = policy_obj.policy_hash()
                target = copy / "test_selectors.py"
                target.write_text(target.read_text(encoding="utf-8") + "\n# policy change\n", encoding="utf-8")
                after_sources = rules.guarded_sources(copy)
                after_hash = policy_obj.policy_hash()
            self.assertNotEqual(after_sources["test_selectors.py"], before_sources["test_selectors.py"])
            self.assertNotEqual(after_hash, before_hash)


if __name__ == "__main__":
    unittest.main()
