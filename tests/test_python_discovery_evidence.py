"""Check Python discovery against the method identities emitted by pytest and unittest."""
from collections import Counter
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, read_manifest
from verrun.evidence.inventory import MethodId
from verrun.feature_evidence import check_python_methods, verify_python_proof
from verrun.quality import new_test_methods


class PythonDiscoveryEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()

    def check_discovery(self, edits, *methods, missing=None):
        """Replay the same proof, including against a declaration the runner missed."""
        _, manifest = read_manifest(self.root, list(edits))
        candidate = {"CHECK-tests": Counter(MethodId("", owner, name) for owner, name in methods)}
        check_python_methods(self.root, manifest, edits, {}, candidate, evidence=self.evidence)
        verify_python_proof(self.evidence, self.root, manifest, edits)
        if missing:
            expanded = {**edits, **missing}
            with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                check_python_methods(self.root, manifest, expanded, {}, candidate)
            with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                verify_python_proof(self.evidence, self.root, manifest, expanded)

    def test_pytest_owner_is_relative_to_the_project_root(self):
        path = "services/shop/tests/test_price.py"
        test = "def test_total(): assert 2 + 2 == 4\n"
        self.check_discovery({path: test}, ("tests.test_price", "test_total"),
                             missing={"services/shop/tests/test_tax.py": test})
        task = dict(red_selector_kind="file_path", test_files=[path])
        reports = {"tests": {MethodId("", "tests.test_price", "test_total"): 1,
                             MethodId("services/other", "tests.test_price", "test_wrong"): 1}}
        self.assertEqual(new_test_methods(task, {}, reports), 1)

    def test_pytest_fixture_is_not_a_test_but_the_test_using_it_must_run(self):
        path = "tests/test_cart.py"
        for decorator in ("import pytest\n@pytest.fixture()", "from pytest import fixture as setup\n@setup"):
            with self.subTest(decorator=decorator):
                source = (decorator + "\ndef test_client(): return {'total': 42}\n"
                          "def test_cart(test_client): assert test_client['total'] == 42\n")
                self.check_discovery({path: source}, ("tests.test_cart", "test_cart"),
                                     missing={path: source + "def test_tax(test_client): assert False\n"})

    def test_pytest_conftest_helper_is_not_collected(self):
        self.check_discovery({
            "tests/conftest.py": ("import pytest\ndef test_payload(): return {'name': 'sample'}\n"
                                  "@pytest.fixture\ndef payload(): return test_payload()\n"),
            "tests/test_item.py": "def test_name(payload): assert payload['name'] == 'sample'\n",
        }, ("tests.test_item", "test_name"))

    def test_pytest_parametrization_does_not_exempt_a_missing_test(self):
        path = "tests/test_item.py"
        source = "import pytest\ndef test_name(): assert 'sample'.isalpha()\n"
        extra = "@pytest.mark.parametrize('name', ['a', 'b'])\ndef test_short(name): assert len(name) == 1\n"
        self.check_discovery({path: source}, ("tests.test_item", "test_name"), missing={path: source + extra})

    def test_flat_pytest_files_with_equal_method_names_need_both_owners(self):
        test = "def test_total(): assert 2 + 2 == 4\n"
        price = {"test_price.py": test}
        tax = {"test_tax.py": test}
        first = ("test_price", "test_total")
        self.check_discovery({**price, **tax}, first, ("test_tax", "test_total"))
        # Two parameter values in one file cannot replace the test in the other.
        self.check_discovery(price, first, first, missing=tax)

    def test_unittest_module_helper_is_not_a_test_method(self):
        path = "tests/test_price.py"
        source = ("import unittest\ndef test_amount(): return 42\n"
                  "class Price(unittest.TestCase):\n"
                  "    def test_total(self): self.assertEqual(test_amount(), 42)\n")
        self.check_discovery({path: source}, (path, "Price.test_total"),
                             missing={path: source + "    def test_tax(self): self.fail()\n"})

    def test_unittest_helper_in_a_support_module_is_not_collected(self):
        path = "tests/test_price.py"
        self.check_discovery({
            "tests/support.py": "def test_amount(): return 42\n",
            path: ("import unittest\nfrom tests.support import test_amount\n"
                   "class Price(unittest.TestCase):\n"
                   "    def test_total(self): self.assertEqual(test_amount(), 42)\n"),
        }, (path, "Price.test_total"))

    def test_unittest_fake_client_can_gain_a_test_named_helper(self):
        helper = "tests/fakes.py"
        path = "tests/test_price.py"
        original = "class Client: pass\nclass FakeClient(Client):\n    pass\n"
        (self.root / helper).parent.mkdir()
        (self.root / helper).write_text(original)
        self.check_discovery({
            helper: original + "    def test_amount(self): return 42\n",
            path: ("import unittest\nfrom tests import fakes\n"
                   "class Price(unittest.TestCase):\n"
                   "    def test_total(self): self.assertEqual(fakes.FakeClient().test_amount(), 42)\n"),
        }, (path, "Price.test_total"))

    def test_unittest_mixin_is_reported_under_the_concrete_case(self):
        path = "tests/test_circle.py"
        self.check_discovery({
            "tests/support.py": "class ShapeTests:\n    def test_shape(self): self.assertTrue(self.round)\n",
            path: ("import unittest\nfrom tests import support\n"
                   "class Circle(support.ShapeTests, unittest.TestCase):\n    round = True\n"),
        }, (path, "Circle.test_shape"))

    def test_unittest_second_file_with_a_real_case_needs_its_own_report(self):
        path = "tests/test_circle.py"
        source = "import unittest\nclass Shape(unittest.TestCase):\n    def test_shape(self): self.assertTrue(True)\n"
        self.check_discovery({path: source}, (path, "Shape.test_shape"),
                             missing={"tests/test_square.py": source})

    def test_a_new_test_module_with_a_forgotten_base_cannot_borrow_another_modules_result(self):
        path = "tests/test_circle.py"
        source = "import unittest\nclass Shape(unittest.TestCase):\n    def test_shape(self): pass\n"
        self.check_discovery({path: source}, (path, "Shape.test_shape"),
                             missing={"tests/test_square.py": "class Square:\n    def test_area(self): assert False\n"})

    def test_missing_async_case_is_detected_next_to_a_passing_sync_case(self):
        path = "tests/test_async.py"
        first = "import unittest\nclass Good(unittest.TestCase):\n    def test_good(self): pass\n"
        for statement, base in [("", "unittest.IsolatedAsyncioTestCase"),
                                ("from unittest import IsolatedAsyncioTestCase as Async\n", "Async")]:
            with self.subTest(base=base):
                source = first + statement + f"class Other({base}):\n    async def test_more(self): pass\n"
                self.check_discovery({path: first}, (path, "Good.test_good"), missing={path: source})
                self.check_discovery({path: source}, (path, "Good.test_good"), (path, "Other.test_more"))

    def test_module_qualified_unittest_base_still_needs_each_method(self):
        path = "tests/test_circle.py"
        source = ("import unittest\nclass Other(unittest.TestCase):\n    def test_other(self): pass\n"
                  "class Circle(helpers.Shape):\n    def test_shape(self): self.assertTrue(True)\n")
        for statement in ("from tests import helpers", "import tests.helpers as helpers"):
            with self.subTest(statement=statement):
                text = statement + "\n" + source
                files = {
                    "tests/helpers.py": "import unittest\nclass Shape(unittest.TestCase): pass\n",
                    path: text,
                }
                with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*Circle.test_shape"):
                    self.check_discovery(files, (path, "Other.test_other"))
                self.check_discovery(files, (path, "Other.test_other"), (path, "Circle.test_shape"),
                                     missing={path: text + "    def test_hidden(self): self.fail()\n"})

    def test_unittest_base_removed_after_subclassing_is_not_a_discovered_case(self):
        path = "tests/test_circle.py"
        source = ("import unittest\nclass Base(unittest.TestCase):\n"
                  "    def test_shape(self): self.assertTrue(self.round)\n"
                  "class Circle(Base):\n    round = True\ndel Base\n")
        hidden = source.replace("del Base\n", "    def test_hidden(self): self.fail()\ndel Base\n")
        self.check_discovery({path: source}, (path, "Circle.test_shape"), missing={path: hidden})
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*Circle.test_shape"):
            self.check_discovery({path: source}, (path, "Other.test_shape"))


if __name__ == "__main__":
    unittest.main()
