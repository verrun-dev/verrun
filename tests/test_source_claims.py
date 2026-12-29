"""File-level proof for reports that identify a package or class rather than a file."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import green_requirements, quality
from verrun.evidence.inventory import MethodId
from verrun.kernel import Blocked

GO = {"report_format": "go_json", "selector_kind": "file_path", "source_prefix": "org/shop",
      "argv": ["go", "test", "-json", "-count=1", "-mod=readonly", "./..."]}
GO_SOURCES = {"p/vat_test.go": "package p\nfunc TestVat(*testing.T) {}",
              "p/fee_test.go": "package p\nfunc TestFee( t *testing.T ) {}"}


def confirm(rule, sources, *methods, baseline=()):
    targets = green_requirements.source_targets(rule, sources)
    scope = {"test_files": list(sources)}
    return quality.new_test_method_files(
        scope, {"before": dict.fromkeys(baseline, 1)}, {"after": dict.fromkeys(methods, 1)},
        each=sorted(targets), targets=targets)


class NamedSourcesTest(unittest.TestCase):
    def test_go_module_and_method_must_both_match(self):
        vat, fee = [MethodId("", "org/shop/p", name) for name in ("TestVat", "TestFee/sub")]
        self.assertEqual(confirm(GO, GO_SOURCES, vat, fee), (2, sorted(GO_SOURCES)))
        for other in (vat, MethodId("", "org/shop/q", "TestFee"), MethodId("", "org/shop/p", "TestFees")):
            with self.subTest(other=other), self.assertRaisesRegex(Blocked, "p/fee_test.go"):
                confirm(GO, GO_SOURCES, vat, other)
        with self.assertRaisesRegex(Blocked, "p/fee_test.go"):
            confirm(GO, GO_SOURCES, vat, fee, baseline=[fee])

    def test_root_and_helpers(self):
        sources = {"a_test.go": "func TestOk(t *testing.T) {}",
                   "b_test.go": "/*\nfunc TestOld(t *testing.T) {}\n*/\nvar s = `\nfunc TestExample(t *testing.T) {}\n`",
                   "c_test.go": "func TestMain(m *testing.M) {}\nfunc Testhelper(t *testing.T) {}"}
        self.assertEqual(confirm(GO, sources, MethodId("", "org/shop", "TestOk")), (1, ["a_test.go"]))

    def test_one_report_cannot_own_two_paths(self):
        sources = dict.fromkeys(["p/a_test.go", "p/b_test.go"], "func TestSame(t *testing.T) {}")
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            confirm(GO, sources, MethodId("", "org/shop/p", "TestSame"))

    def test_trx_uses_qualified_class_and_skips_helpers(self):
        rule = {"report_format": "trx"}
        sources = {name + ".cs": f"namespace {name}; public class Cost {{ [Fact] public void Vat() {{}} }}"
                   for name in ["Order", "Checkout"]}
        sources["Helper.cs"] = "public class Helper {}"
        order, checkout = [MethodId("", name + ".Cost", "Vat") for name in ["Order", "Checkout"]]
        with self.assertRaisesRegex(Blocked, "Order.cs"):
            confirm(rule, sources, checkout)
        self.assertEqual(confirm(rule, sources, order, checkout), (2, ["Checkout.cs", "Order.cs"]))

    def test_multi_file_red_only_for_whole_go_package_run_with_verified_failures(self):
        def red(rule, *origins, marker="our marker"):
            failures = [dict(suite="p", test=name, origin=path + "::" + name, message=marker)
                        for name, path in zip(("TestVat", "TestFee"), origins)]
            counts = dict(tests=4, failures=len(failures), errors=0, skipped=0)
            task = dict(test_files=list(GO_SOURCES), red_suite="p/vat_test.go", red_marker="our marker")
            return quality.expected_red(SimpleNamespace(code=1, stdout=""), counts, failures, task, rule)
        self.assertTrue(red(GO, *GO_SOURCES))
        self.assertFalse(red(GO, "p/fee_test.go"))
        self.assertFalse(red(GO, "p/vat_test.go", "p/other_test.go"))
        self.assertFalse(red(GO, *GO_SOURCES, marker="other"))
        for other in (dict(GO, argv=["go", "test", "-run", "TestVat", "./..."]),
                      dict(GO, argv=["pytest", "p/vat_test.go"]), dict(GO, report_format="junit")):
            self.assertFalse(red(other, *GO_SOURCES))
