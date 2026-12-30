"""A test that a class inherits is reported under that class, and GREEN must find it there."""
from collections import Counter
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, read_manifest
from verrun.evidence.inventory import MethodId
from verrun.feature_evidence import check_python_methods, verify_python_proof


TAX = "tests/test_tax.py"
SHARED = "class Shared:\n    def test_tax(self): self.assertTrue(self.rate)\n"
HEAD = "import unittest\n" + SHARED
HEIR = "class Tax(Shared, unittest.TestCase): rate = 1\n"
OWN = "class Rate(unittest.TestCase):\n    def test_rate(self): pass\n"
# Another new file of the same change. Its test always runs, and must never stand in for the tests of TAX.
OTHER = {"tests/test_price.py": "import unittest\nclass Price(unittest.TestCase):\n    def test_price(self): pass\n"}
OTHER_RAN = ("tests/test_price.py", "Price", "test_price")


def module(path):
    return path.removesuffix(".py").replace("/", ".")


# What each kind of report calls the test of a class in a file: an owner and a name.
REPORTS = {
    "unittest": lambda path, owner, test: (path, f"{owner}.{test}"),
    "pytest with file": lambda path, owner, test: (path, test),
    "pytest": lambda path, owner, test: (f"{module(path)}.{owner}", test),
    "module only": lambda path, owner, test: (module(path), test),
}
PYTEST = [name for name in REPORTS if name != "unittest"]


class InheritedTestEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def manifest(self, edits):
        existing = {file.relative_to(self.root).as_posix() for file in self.root.glob("tests/*.py")}
        return read_manifest(self.root, sorted({*edits, *existing}))[1]

    def inventory(self, report, ran):
        return {"CHECK-tests": Counter(MethodId("", *REPORTS[report](*test)) for test in ran)}

    def accept(self, files, *ran, report="unittest", before=()):
        """These tests of TAX ran. Both the build and a replay of its proof accept the files."""
        edits, evidence = {**OTHER, **files}, self.root / "accepted"
        manifest = self.manifest(edits)
        check_python_methods(self.root, manifest, edits,
                             self.inventory(report, [(TAX, *test.split(".")) for test in before]),
                             self.inventory(report, [OTHER_RAN, *((TAX, *test.split(".")) for test in ran)]),
                             evidence=evidence)
        verify_python_proof(evidence, self.root, manifest, edits)

    def refuse(self, files, message, *ran, report="unittest"):
        """Only these tests of TAX ran. Both the build and a replay of its proof stop."""
        edits, evidence = {**OTHER, **files}, self.root / "refused"
        manifest = self.manifest(edits)
        candidate = self.inventory(report, [OTHER_RAN, *((TAX, *test.split(".")) for test in ran)])
        with self.assertRaisesRegex(Blocked, "^MISSING_EVIDENCE: GREEN did not confirm .*" + message):
            check_python_methods(self.root, manifest, edits, {}, candidate)
        # The proof of the same reports, saved by a change that has only the other file.
        check_python_methods(self.root, manifest, OTHER, {}, candidate, evidence=evidence)
        with self.assertRaisesRegex(Blocked, "^MISSING_EVIDENCE: GREEN did not confirm .*" + message):
            verify_python_proof(evidence, self.root, manifest, edits)

    def test_a_file_with_only_inherited_tests_needs_a_result_of_its_own(self):
        for report in REPORTS:
            with self.subTest(report=report):
                self.accept({TAX: HEAD + HEIR}, "Tax.test_tax", report=report)
                self.refuse({TAX: HEAD + HEIR}, TAX, report=report)

    def test_every_class_that_inherits_the_test_must_report_it(self):
        source = HEAD + HEIR + "class Vat(Shared, unittest.TestCase): rate = 2\n"
        self.refuse({TAX: source}, "Vat.test_tax", "Tax.test_tax")
        self.refuse({TAX: HEAD + HEIR + OWN}, "Tax.test_tax", "Rate.test_rate")
        for report in REPORTS:  # a report without class names cannot tell the two apart, and does not have to
            with self.subTest(report=report):
                self.accept({TAX: source}, "Tax.test_tax", "Vat.test_tax", report=report)

    def test_a_test_is_followed_through_the_classes_in_between(self):
        source = HEAD + "class Rated(Shared): rate = 1\nclass Tax(Rated, unittest.TestCase): pass\n"
        self.accept({TAX: source}, "Tax.test_tax")
        self.refuse({TAX: source}, "Tax.test_tax")

    def test_pytest_also_collects_heirs_without_a_test_case(self):
        source = SHARED + "class TestTax(Shared): rate = 1\n"
        for report in PYTEST:
            with self.subTest(report=report):
                self.accept({TAX: source}, "TestTax.test_tax", report=report)
                self.refuse({TAX: source}, TAX, report=report)

    def test_a_test_case_from_a_library_is_known_by_its_reports(self):
        source = "from library.testing import TestCase\n" + SHARED + "class Tax(Shared, TestCase): rate = 1\n"
        self.accept({TAX: source}, "Tax.test_tax")
        self.refuse({TAX: source}, TAX)

    def test_an_imported_mixin_is_accepted_when_its_heir_ran(self):
        files = {"tests/support.py": SHARED, TAX: "import unittest\nfrom tests.support import Shared\n" + HEIR}
        for report in REPORTS:
            with self.subTest(report=report):
                self.accept(files, "Tax.test_tax", report=report)
                self.accept({**files, TAX: files[TAX] + OWN}, "Tax.test_tax", "Rate.test_rate", report=report)

    def test_a_file_that_inherits_every_test_from_another_file_needs_a_result_of_its_own(self):
        for statement, base in (("from tests.support import Shared", "Shared"),
                                ("from .support import Shared as Rates", "Rates"),
                                ("from tests import support", "support.Shared"),
                                ("import tests.support", "tests.support.Shared")):
            source = f"import unittest\n{statement}\nclass Tax({base}, unittest.TestCase): rate = 1\n"
            for report in REPORTS:
                with self.subTest(statement=statement, report=report):
                    self.accept({"tests/support.py": SHARED, TAX: source}, "Tax.test_tax", report=report)
                    self.refuse({"tests/support.py": SHARED, TAX: source}, TAX, report=report)

    def test_a_new_file_may_inherit_from_an_existing_one_and_through_others(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/rates.py").write_text(SHARED)
        (self.root / "tests/support.py").write_text("from tests.rates import Shared\nclass Rated(Shared): rate = 1\n")
        source = "import unittest\nfrom tests.support import Rated\nclass Tax(Rated, unittest.TestCase): pass\n"
        self.accept({TAX: source}, "Tax.test_tax")
        self.refuse({TAX: source}, "Tax.test_tax")
        declined = source.replace("pass", "test_tax = None")
        self.accept({TAX: declined})

    def test_inheritance_through_imports_stops_at_the_same_limit_as_test_class_discovery(self):
        from verrun.technologies._python_discovery import MAX_IMPORT_DEPTH, _heirs

        seen = []

        def source(path):
            seen.append(path)
            return f"from tests.layer{len(seen) + 1} import Base\nclass Base(Base): pass\n"

        _heirs(TAX, "from tests.layer1 import Base\nclass Tax(Base): pass\n", source)
        self.assertLessEqual(len(seen), MAX_IMPORT_DEPTH + 1)
        self.assertIn("tests/layer1.py", seen)

    def test_only_tests_that_can_be_read_are_required(self):
        for text in ("import unittest\nfrom library import Shared\nclass Tax(Shared, unittest.TestCase): pass\n",
                     "import unittest\nclass Tax(unittest.TestCase): pass\n", "RATE = 1\n", "def broken(:\n"):
            with self.subTest(text=text):
                self.accept({TAX: text})
        fixture = "import pytest\nclass Shared:\n    @pytest.fixture\n    def test_rate(self): return 1\n"
        source = "from tests.support import Shared\nclass TestTax(Shared): pass\n"
        for report in PYTEST:
            with self.subTest(report=report):
                self.accept({"tests/support.py": fixture, TAX: source}, report=report)

    def test_a_class_may_replace_or_decline_an_inherited_test(self):
        replaced = "class Vat(Shared, unittest.TestCase):\n    def test_tax(self): pass\n"
        for declined in ("test_tax = None", "\n    if True: test_tax = None"):
            with self.subTest(declined=declined):
                source = HEAD + HEIR + f"class Exempt(Shared, unittest.TestCase): {declined}\n" + replaced
                self.accept({TAX: source}, "Tax.test_tax", "Vat.test_tax")
                self.refuse({TAX: source}, "Vat.test_tax", "Tax.test_tax")

    def test_a_class_that_ran_may_have_dropped_an_inherited_test_when_it_was_made(self):
        source = ("import unittest\nclass Shared:\n    vat = None\n"
                  "    def __init_subclass__(cls):\n        if not cls.vat: cls.test_vat = None\n"
                  "    def test_tax(self): self.assertTrue(self.rate)\n"
                  "    def test_vat(self): self.assertTrue(self.vat)\n" + HEIR)
        for report in ("unittest", "pytest with file"):  # the reports that show that the class or the file ran
            with self.subTest(report=report):
                self.accept({TAX: source}, "Tax.test_tax", report=report)
                self.refuse({TAX: source}, TAX, report=report)

    def test_the_leftmost_base_decides_which_test_is_inherited(self):
        source = HEAD + HEIR + "class Exempt: test_tax = None\n"
        self.accept({TAX: source + "class Vat(Exempt, Shared, unittest.TestCase): rate = 2\n"}, "Tax.test_tax")
        self.refuse({TAX: source + "class Vat(Shared, Exempt, unittest.TestCase): rate = 2\n"},
                    "Vat.test_tax", "Tax.test_tax")

    def test_a_deleted_heir_is_not_collected(self):
        source = HEAD + "class Base(Shared, unittest.TestCase): rate = 1\nclass Tax(Base): pass\ndel Base\n"
        self.accept({TAX: source}, "Tax.test_tax")
        self.refuse({TAX: source}, "Tax.test_tax")

    def test_pytest_leaves_out_an_abstract_base(self):
        source = (HEAD + "class Base(Shared, unittest.TestCase): __test__ = False\n"
                  "class Tax(Base):\n    __test__ = True\n    rate = 1\n")
        for report in PYTEST:
            with self.subTest(report=report):
                self.accept({TAX: source}, "Tax.test_tax", report=report)
                self.refuse({TAX: source}, TAX, report=report)

    def test_a_helper_that_inherits_a_test_named_method_is_not_a_test(self):
        helpers = "class Client:\n    def test_connection(self): return True\nclass FakeClient(Client): pass\n"
        own = "import unittest\n" + helpers + "class Tax(unittest.TestCase):\n    def test_tax(self): pass\n"
        elsewhere = {"tests/support.py": HEAD + "class Contract(Shared, unittest.TestCase): rate = 0\n",
                     TAX: "from tests import support\n" + helpers + "class Tax(support.Contract): rate = 1\n"}
        for report in REPORTS:
            with self.subTest(report=report):
                self.accept({TAX: own}, "Tax.test_tax", report=report)
                self.accept(elsewhere, "Tax.test_tax", report=report)
        # pytest collects a class by this name, unittest does not.
        self.accept({TAX: own.replace("FakeClient", "TestClient")}, "Tax.test_tax")

    def test_an_equal_name_in_the_file_needs_no_second_result_from_a_report_without_classes(self):
        source = HEAD + HEIR + "class Rate(unittest.TestCase):\n    def test_tax(self): pass\n"
        for report in REPORTS:
            with self.subTest(report=report):
                self.accept({TAX: source}, "Tax.test_tax", "Rate.test_tax", report=report)

    def test_an_old_test_that_moved_to_a_mixin_is_not_a_new_one(self):
        (self.root / TAX).parent.mkdir()
        (self.root / TAX).write_text("import unittest\nclass Tax(unittest.TestCase):\n    rate = 1\n"
                                     "    def test_tax(self): self.assertTrue(self.rate)\n")
        for report in REPORTS:
            with self.subTest(report=report):
                self.accept({TAX: HEAD + HEIR}, "Tax.test_tax", report=report, before=["Tax.test_tax"])


if __name__ == "__main__":
    unittest.main()
