"""Writer additions may extend a JVM test file without changing existing tests."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import _jvm_test_rules as rules


class JvmTestAnchorTest(unittest.TestCase):
    def test_java_insertions_in_existing_test_are_refused_even_under_nested_braces(self):
        old = """class Cases {
    @org.junit.jupiter.params.ParameterizedTest
    @ValueSource(strings = {"{", "}"})
    void price(String name) {
        // }
        if (name != null) {
            assertTrue(ok(name));
        }
    }
}
"""
        for anchor in ("        //", "            assertTrue", "        }"):
            with self.subTest(anchor=anchor):
                new = old.replace(anchor, "        if (true) return;\n" + anchor)
                self.assertIn("Cases.java", rules.inserted_in_test("Cases.java", old, new))

    def test_kotlin_quoted_name_string_and_multiline_expression(self):
        for method in ("@Test fun `brace } in name`() {\n    println(\"}\")\n    check()\n}",
                       "@RepeatedTest(2) fun test() = runTest {\n    check()\n}",
                       "@Test fun test() =\n    check()"):
            with self.subTest(method=method):
                old = "class Price {\n" + method + "\n}\n"
                new = old.replace("    check()", "    return\n    check()")
                self.assertIn("Price.kt", rules.inserted_in_test("Price.kt", old, new))

    def test_new_tests_imports_fields_and_changes_in_unannotated_helpers_are_allowed(self):
        old = """class Cases {
    // @Test
    void helper() {
        log();
    }
    @Test void price() {
        assertTrue(ok());
    }
}
"""
        new = "import java.util.*;\n" + old.replace("        log();", "        log();\n        check();")
        new = new.replace("    @Test", "    int price;\n    @Test void tax() {\n        assertTrue(ok());\n    }\n    @Test")
        self.assertIsNone(rules.inserted_in_test("Cases.java", old, new))
        self.assertIsNone(rules.inserted_in_test("Cases.java", "", old))
