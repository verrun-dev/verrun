"""Who uses the files of the approved scope: what is said, what is left out and what bounds it."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import scope_users
from verrun.classification import file_rules

RULES = file_rules({"source_extensions": [".kt"], "production_directories": ["src/main"],
                    "test_directories": ["src/test"], "documentation_extensions": [".md"],
                    "documentation_files": ["README.md"], "documentation_directories": ["docs"]})
ORDER = "src/main/kotlin/shop/OrderLine.kt"
PRICE = "src/main/kotlin/shop/Price.kt"
CART = "src/main/kotlin/shop/Cart.kt"
ORDER_TEST = "src/test/kotlin/shop/OrderLineTest.kt"
CART_TEST = "src/test/kotlin/shop/CartTest.kt"
TEXTS = {
    ORDER: "package shop\nclass OrderLine(val price: Price)\n",
    PRICE: "package shop\nclass Price\n",
    CART: "package shop\nimport shop.OrderLine\nclass Cart(val lines: List<OrderLine>)\n",
    ORDER_TEST: "package shop\nimport shop.OrderLine\nclass OrderLineTest\n",
    CART_TEST: "package shop\nclass CartTest { val line = OrderLine(Price()) }\n",
}


class Project:
    """A project held in memory. It records what was searched for and what was read."""

    def __init__(self, texts=None):
        self.texts = dict(TEXTS if texts is None else texts)
        self.manifest = {path: {"kind": "F"} for path in self.texts}
        self.read, self.searched = [], []

    def text(self, path):
        self.read.append(path)
        return self.texts.get(path)

    def search(self, code, names):
        self.searched.append(names)
        return {path for path in code if any(name in self.texts.get(path, "") for name in names)}

    def users(self, scope, **options):
        found = scope_users.users(scope, self.manifest, RULES, self.text, self.search, **options)
        return found if found is None else json.loads(found)


class ScopeUsersTest(unittest.TestCase):
    def test_imports_and_name_matches_are_told_apart_and_tests_come_first(self):
        project = Project()
        self.assertEqual(project.users([ORDER]), {"used": {"OrderLine": 3}, "users": [
            {"file": CART_TEST, "names": ["OrderLine"]}, {"file": ORDER_TEST, "imports": ["OrderLine"]},
            {"file": CART, "imports": ["OrderLine"]}]})
        self.assertEqual(project.searched, [["OrderLine"]])
        self.assertEqual(project.read, [CART_TEST, ORDER_TEST, CART], "the tests are read first, and never the scope")

    def test_one_row_for_a_user_of_several_scope_files_and_the_best_connected_first(self):
        project = Project()
        project.texts[ORDER_TEST] = "package shop\nimport shop.OrderLine\nimport shop.Price\nclass OrderLineTest\n"
        self.assertEqual(project.users([ORDER, PRICE]), {"used": {"OrderLine": 3, "Price": 1}, "users": [
            {"file": ORDER_TEST, "imports": ["OrderLine", "Price"]}, {"file": CART_TEST, "names": ["OrderLine"]},
            {"file": CART, "imports": ["OrderLine"]}]})

    def test_a_user_inside_the_scope_is_left_out(self):
        self.assertEqual(Project().users([ORDER, ORDER_TEST, CART]),
                         {"used": {"OrderLine": 1}, "users": [{"file": CART_TEST, "names": ["OrderLine"]}]})
        self.assertIsNone(Project().users([ORDER, ORDER_TEST, CART, CART_TEST]), "nothing outside the scope uses it")

    def test_a_one_word_name_counts_only_on_an_import_line(self):
        project = Project()
        self.assertIsNone(project.users([PRICE]), "Price is an ordinary word where OrderLine.kt and CartTest.kt use it")
        self.assertEqual(sorted(project.read), sorted([CART_TEST, ORDER]), "both were read, and neither states it")
        project.texts[CART_TEST] = "package shop\nimport shop.Price\nclass CartTest\n"
        self.assertEqual(project.users([PRICE]), {"used": {"Price": 1}, "users": [{"file": CART_TEST, "imports": ["Price"]}]})

    def test_two_scope_files_of_one_name_are_given_by_their_paths(self):
        other = "src/main/kotlin/billing/OrderLine.kt"
        project = Project({**TEXTS, other: "package billing\nclass OrderLine\n",
                           "src/test/kotlin/billing/InvoiceTest.kt": "import billing.OrderLine\n"})
        found = project.users([ORDER, other])
        self.assertEqual(found["used"], {ORDER: 2, other: 1},
                         "CartTest.kt names OrderLine without an import: which of the two it means is not known")
        self.assertIn({"file": "src/test/kotlin/billing/InvoiceTest.kt", "imports": [other]}, found["users"])

    def test_a_new_file_and_a_file_that_is_not_code_have_no_users(self):
        project = Project()
        project.manifest["README.md"] = {"kind": "F"}
        project.manifest["src/main/kotlin/shop/Link.kt"] = {"kind": "L"}
        self.assertIsNone(project.users(["src/main/kotlin/shop/New.kt", "README.md", "src/main/kotlin/shop/Link.kt"]))
        self.assertEqual(project.searched, [], "nothing is searched for when no scope file exists as code")
        self.assertEqual(project.read, [])

    def test_without_a_search_nothing_is_claimed(self):
        project = Project()
        project.search = lambda code, names: None
        self.assertIsNone(project.users([ORDER]), "no search is not the same as no users")
        self.assertEqual(project.read, [])

    def test_only_files_of_the_approved_manifest_take_part(self):
        project = Project()
        stray = "src/test/kotlin/shop/StrayTest.kt"
        project.texts[stray] = "import shop.OrderLine\n"
        project.search = lambda code, names: {stray, ORDER_TEST, "src/test/kotlin/shop/Line\nBreakTest.kt"}
        self.assertEqual(project.users([ORDER])["users"], [{"file": ORDER_TEST, "imports": ["OrderLine"]}])
        self.assertEqual(project.read, [ORDER_TEST])

    def test_a_file_that_cannot_be_read_is_passed_over(self):
        project = Project()
        del project.texts[ORDER_TEST]
        project.search = lambda code, names: {ORDER_TEST, CART}
        self.assertEqual(project.users([ORDER]), {"used": {"OrderLine": 1}, "users": [{"file": CART, "imports": ["OrderLine"]}]})

    def test_more_users_than_are_read_or_fit_are_counted(self):
        texts = {ORDER: TEXTS[ORDER]}
        tests = [f"src/test/kotlin/shop/Case{number:03}Test.kt" for number in range(scope_users.READS + 5)]
        texts.update({path: "import shop.OrderLine\n" for path in tests})
        project = Project(texts)
        text = scope_users.users([ORDER], project.manifest, RULES, project.text, project.search)
        self.assertLessEqual(len(text.encode()), scope_users.LIMIT)
        found = json.loads(text)
        self.assertEqual(found["unread"], 5, "what was not read is said")
        self.assertEqual(len(project.read), scope_users.READS)
        self.assertEqual(found["used"], {"OrderLine": scope_users.READS}, "every user that was read is counted")
        self.assertEqual([row["file"] for row in found["users"]], tests[:len(found["users"])], "whole rows, in order")
        self.assertEqual(found["omitted"], scope_users.READS - len(found["users"]))
        self.assertGreater(found["omitted"], 0)
        self.assertIsNone(scope_users.users([ORDER], project.manifest, RULES, project.text, project.search, limit=40),
                          "an answer without a single row says nothing")


if __name__ == "__main__":
    unittest.main()
