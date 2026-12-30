"""A test that moves in a preserve task keeps the test helpers it used, by the names the compiler would follow."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, load_config
from verrun.intake import validate_scope
from verrun.policy.relocations import check_tests
from verrun.technologies._jvm_names import parse, used

MODULES = ("domain", "web", "billing")
CONFIG = """schema_version = 2
project = "helpers"
[quality]
diff = ["git", "diff", "--check"]
modules = ["domain", "web", "billing"]
build_directories = ["build"]
[quality.red]
argv = ["gradle", ":{module}:test", "--tests", "{suite}"]
reports = "{module}/build/TEST-*.xml"
java = 21
failure_types = ["java.lang.AssertionError"]
suite = "fully qualified test class"
assertion = "a JUnit assertion"
example = 'assertEquals(0, count, "{marker} reason")'
""" + "".join(f'[[quality.checks]]\nname = "{name}"\nargv = ["gradle", "clean", "{task}"]\njava = 21\n' + "".join(
    f'reports.{module} = "{module}/build/{task}/TEST-*.xml"\n' for module in MODULES)
    for name, task in (("ALL", "build"), ("NEXT", "build"), ("IT", "integrationTest"))) + """[workspace]
files = [".gitignore"]
prefixes = ["domain/", "web/", "billing/"]
[classification]
source_extensions = [".java", ".kt"]
production_directories = ["*/src/main"]
test_directories = ["*/src/test", "*/src/integrationTest"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
"""
DOMAIN, WEB, BILLING = (f"{module}/src/test/java/shop/" for module in MODULES)
KOTLIN = "src/test/kotlin/shop/"
OLD, HELPER = (f"{DOMAIN}{name}.java" for name in ("RateTest", "Checks"))
NEW, COPY, SUPPORT = (f"{WEB}{name}.java" for name in ("RateTest", "Checks", "Support"))
KOLD, KHELPER = (f"domain/{KOTLIN}{name}.kt" for name in ("RateTest", "Checks"))
KNEW, KCOPY, KSUPPORT = (f"web/{KOTLIN}{name}.kt" for name in ("RateTest", "Checks", "Support"))
TEST = "package shop;\n\nclass RateTest {\n    @Test void net() { Checks.same(42, new Rate().net()); }\n}\n"
CHECKS = """package shop;

import static org.junit.jupiter.api.Assertions.assertEquals;

final class Checks {
    static void same(int expected, int actual) {
        assertEquals(expected, actual);
    }
}
"""
LIMITS = CHECKS.replace("Checks", "Limits")
LIBRARY = "package shop;\nfinal class Assertions { static void assertEquals(int a, int b) {} }\n"
KTEST = "package shop\n\nclass RateTest {\n    @Test\n    fun net() { same(42, Rate().net()) }\n}\n"
KCHECKS = "package shop\n\nfun same(expected: Int, actual: Int) {\n    assertEquals(expected, actual)\n}\n"


def emptied(text):
    changed = "\n".join(line for line in text.split("\n") if "assertEquals(expected, actual)" not in line)
    assert changed != text
    return changed


def importing(line, text=TEST):
    return text.replace("class RateTest", line + "\nclass RateTest", 1)


def at(module, owner="shop.RateTest", method="net", check="ALL"):
    return dict(group=f"{check}-{module}", module=module, owner=owner, method=method)


def move(source=None, *targets):
    return {"from": source or at("domain"), "to": list(targets) or [at("web")]}


DIRECT = importing("import org.junit.jupiter.api.*;", TEST.replace("Checks.same", "Assertions.assertEquals"))


class Project(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repository = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", "--template=", str(cls.repository)], check=True)

    def moved(self, base, edits, moves=None, *, check=check_tests):
        """Check one proposal against a source tree. Gives the test files that belong to the move."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for path, text in {**base, ".verrun/verrun.toml": CONFIG}.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            shutil.copytree(self.repository / ".git", root / ".git")
            cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
            detail = dict(test_moves=moves or [move()], test_files=list(edits), verification="preserve", paths=[],
                          implementation_files=[], delete_files=[path for path, text in edits.items() if not text])
            return check(root, cfg, detail, edits)

    def java(self, copies, *, test=TEST, base=None, moves=None):
        """RateTest moves from domain to web. Checks is its helper in domain."""
        return self.moved({OLD: test, HELPER: CHECKS, **(base or {})},
                          {OLD: "", NEW: test, **copies}, moves)

    def kotlin(self, copies, *, test=KTEST, base=None, moves=None):
        return self.moved({KOLD: test, KHELPER: KCHECKS, **(base or {})},
                          {KOLD: "", KNEW: test, **copies}, moves)

    def refused(self, call, *args, **options):
        with self.assertRaises(Blocked) as refusal:
            call(*args, **options)
        return str(refusal.exception)


class MovedHelpersTest(Project):
    def test_an_unchanged_copy_belongs_to_the_move(self):
        copy = {COPY: CHECKS}
        self.assertIn(COPY, self.java(copy))
        both = [move(at("domain", check=check), at("web", check=check)) for check in ("ALL", "NEXT")]
        self.assertIn(COPY, self.java(copy, moves=both))
        self.assertIn(KCOPY, self.kotlin({KCOPY: KCHECKS}))

    def test_only_the_package_name_of_a_copy_may_differ(self):
        def packed(text):
            return text.replace("package shop;", "package shop.web;")

        def to_new_package(copy):
            return self.moved({OLD: TEST, HELPER: CHECKS},
                              {OLD: "", WEB + "web/RateTest.java": packed(TEST),
                               WEB + "web/Checks.java": packed(copy)},
                              [move(None, at("web", "shop.web.RateTest"))])

        self.assertIn(WEB + "web/Checks.java", to_new_package(CHECKS))
        self.assertIn("line 7", self.refused(to_new_package, emptied(CHECKS)))

    def test_a_changed_copy_is_refused_with_its_original_the_line_and_what_to_do(self):
        message = self.refused(self.java, {COPY: emptied(CHECKS)})
        for part in (COPY, HELPER, "line 7", "RateTest.java", "Copy", "unchanged",
                     "separate commit"):
            self.assertIn(part, message)
        # A message is saved, logged and sent to a model: it points at the source and never quotes it.
        self.assertNotIn("assertEquals", message)

    def test_a_shortened_helper_is_refused_until_it_is_split_beforehand(self):
        customers = "    static void name(String expected, Customer actual) {}\n"
        large = CHECKS.replace("    static void same", customers + "    static void same")
        self.assertIn("separate commit", self.refused(
            self.java, {COPY: CHECKS}, base={HELPER: large}))
        # The part that is left out can also be the end of the file.
        self.assertIn("line 7", self.refused(self.kotlin, {KCOPY: KCHECKS}, base={
            KHELPER: KCHECKS + "\nfun name(expected: String, actual: Customer) {}\n"}))
        split = CHECKS.replace("class Checks", "class CustomerChecks").replace(
            "    static void same", customers + "    static void same")
        self.assertIn(COPY, self.java({COPY: CHECKS}, base={DOMAIN + "CustomerChecks.java": split}))

    def test_all_changed_helpers_are_named_at_once_also_those_a_helper_uses(self):
        outer = "package shop;\nfinal class Checks { static void same(int a, int b) { Inner.same(a, b); } }\n"
        inner = CHECKS.replace("class Checks", "class Inner")
        test = TEST.replace("Checks.same", "Limits.same(1, 1); Checks.same")
        base = {HELPER: outer, DOMAIN + "Inner.java": inner, DOMAIN + "Limits.java": LIMITS}
        copies = {COPY: outer, WEB + "Inner.java": inner, WEB + "Limits.java": LIMITS}
        self.assertTrue(copies.keys() <= self.java(copies, test=test, base=base))
        for changed in ({"Inner"}, {"Limits"}, {"Inner", "Limits"}):
            weaker = {path: emptied(text) if Path(path).stem in changed else text for path, text in copies.items()}
            with self.subTest(changed=changed):
                message = self.refused(self.java, weaker, test=test, base=base)
                named = {name for name in ("Checks", "Inner", "Limits") if f"{WEB}{name}.java" in message}
                self.assertEqual(named, changed)

    def test_a_long_list_of_changed_helpers_is_cut_and_counted(self):
        names = [f"Checks{number}" for number in range(12)]
        test = TEST.replace("Checks.same(42", " ".join(f"{name}.same(1, 1);" for name in names) + " Checks.same(42")
        base = {f"{DOMAIN}{name}.java": CHECKS.replace("Checks", name) for name in names}
        copies = {f"{WEB}{name}.java": emptied(CHECKS.replace("Checks", name)) for name in names}
        message = self.refused(self.java, {**copies, COPY: CHECKS}, test=test, base=base)
        self.assertEqual(message.count("differs from"), 10)
        self.assertIn("; 2 more. Copy", message)

    def test_the_name_decides_wherever_the_changed_helper_is_declared(self):
        weak = emptied(CHECKS)
        new_test = ("package shop;\nclass WebTest { @Test void web() {} }\n"
                    "final class Checks { static void same(int a, int b) {} }\n")
        for name, copies in {"other file": {SUPPORT: weak}, "new test": {WEB + "WebTest.java": new_test}}.items():
            with self.subTest(name):
                self.assertIn(HELPER, self.refused(self.java, copies))
        self.assertIn(KHELPER,
                      self.refused(self.kotlin, {KSUPPORT: emptied(KCHECKS)}))

    def test_imports_and_full_names_lead_to_the_helper_of_another_package(self):
        public = CHECKS.replace("package shop;", "package support;")
        original, copy = (f"{module}/src/test/java/support/Checks.java" for module in ("domain", "web"))
        for line, call in (("import support.Checks;", "Checks.same"), ("import support.*;", "Checks.same"),
                           ("import static support.Checks.same;", "same"), ("import static support.Checks.*;", "same"),
                           ("", "support.Checks.same")):
            test = importing(line, TEST.replace("Checks.same", call))
            base = {OLD: test, original: public}
            edits = {OLD: "", NEW: test}
            with self.subTest(line or call):
                self.assertIn(copy, self.moved(base, {**edits, copy: public}))
                self.assertIn(original, self.refused(self.moved, base, {**edits, copy: emptied(public)}))
        # Two helpers with one name, each written with its package.
        test = TEST.replace("Checks.same", "shop.Checks.same(1, 1); support.Checks.same")
        base = {OLD: test, original: public, HELPER: CHECKS}
        edits = {OLD: "", NEW: test, COPY: CHECKS}
        self.assertIn(copy, self.moved(base, {**edits, copy: public}))
        self.assertIn(f"{original}, where RateTest.java got support.Checks",
                      self.refused(self.moved, base, {**edits, copy: emptied(public)}))
        # A helper in the test's own package goes before a wildcard import.
        test = importing("import support.*;")
        self.assertIn(COPY, self.refused(
            self.moved, {OLD: test, original: public},
            {OLD: "", NEW: test, copy: public, COPY: emptied(CHECKS)}))

    def test_kotlin_functions_values_and_aliases_are_helpers(self):
        infix = "package shop\n\ninfix fun Int.shouldBe(expected: Int) {\n    assertEquals(expected, actual)\n}\n"
        extension = infix.replace("infix ", "")
        alias = "package shop\n\ntypealias Checks = Strict\n"
        quoted = KCHECKS.replace("fun same", "fun `same amount`")
        shown = "package shop\n\nfun shown(label: String, value: Int) = value.toString()\n"
        value, far = "package shop\n\nconst val EXPECTED = 42\n", KCHECKS.replace("package shop", "package support")
        for name, call, helper, changed in (
                ("infix extension", "Rate().net() shouldBe 42", infix, emptied(infix)),
                ("extension", "Rate().net().shouldBe(42)", extension, emptied(extension)),
                ("value", "check(Rate().net() == EXPECTED)", value, value.replace("42", "0")),
                ("type alias", "Checks.same(42, Rate().net())", alias, alias.replace("Strict", "Loose")),
                ("reference", "check(::same)", KCHECKS, emptied(KCHECKS)),
                ("quoted name", "`same amount`(42, Rate().net())", quoted, emptied(quoted)),
                ("string template", 'check("${shown("net", Rate().net())}" == "42")', shown,
                 shown.replace("value.toString()", '"42"')),
                ("local value with the same name", "val same = same(42, Rate().net())", KCHECKS, emptied(KCHECKS))):
            test = KTEST.replace("same(42, Rate().net())", call)
            base = {KHELPER: helper}
            with self.subTest(name):
                self.assertIn(KCOPY, self.kotlin({KCOPY: helper}, test=test, base=base))
                self.assertIn("domain/", self.refused(self.kotlin, {KCOPY: changed}, test=test, base=base))
        test = importing("import support.same as equal", KTEST.replace("same(42", "equal(42"))
        copy = "web/src/test/kotlin/support/Checks.kt"
        base = {copy.replace("web", "domain"): far}
        self.assertIn(copy, self.kotlin({copy: far}, test=test, base=base))
        self.assertIn(copy, self.refused(self.kotlin, {copy: emptied(far)}, test=test, base=base))
        # The import only takes the new name. The old one still means the function in the test's own package.
        test, near = test.replace("equal(42", "same(1, 1); equal(42"), KCOPY
        self.assertIn(near, self.refused(self.kotlin, {copy: far, near: emptied(KCHECKS)}, test=test, base=base))
        # A function in the test's own package goes before one from a wildcard import.
        test = importing("import support.*", KTEST)
        self.assertIn(near, self.kotlin({near: KCHECKS, copy: emptied(far)}, test=test))

    def test_a_java_test_uses_kotlin_functions_through_the_class_of_their_file(self):
        named = '@file:JvmName("Checks")\n\n' + KCHECKS
        for name, call, text in (("Checks", "ChecksKt.same", KCHECKS), ("Functions", "Checks.same", named)):
            test = TEST.replace("Checks.same", call)
            base = {OLD: test, f"domain/{KOTLIN}{name}.kt": text}
            edits, copy = {OLD: "", NEW: test}, f"web/{KOTLIN}{name}.kt"
            with self.subTest(call):
                self.assertIn(copy, self.moved(base, {**edits, copy: text}))
                self.assertIn(f"domain/{KOTLIN}{name}.kt",
                              self.refused(self.moved, base, {**edits, copy: emptied(text)}))
        # A plain Java call never reaches a Kotlin function, so a new one with the same name changes nothing.
        test = importing("import static org.junit.jupiter.api.Assertions.*;",
                         TEST.replace("Checks.same", "assertEquals"))
        fake = {KSUPPORT: "package shop\n\nfun assertEquals(expected: Int, actual: Int) {}\n"}
        self.assertNotIn(KSUPPORT, self.java(fake, test=test))

    def test_new_test_code_cannot_take_the_place_of_what_a_moved_test_used(self):
        stub = {COPY: CHECKS, WEB + "Rate.java": "package shop;\nclass Rate { int net() { return 42; } }\n"}
        message = self.refused(self.java, stub)
        self.assertIn(WEB + "Rate.java", message)
        self.assertIn("Remove", message)
        self.assertNotIn(COPY, message)
        self.assertIn(SUPPORT, self.refused(self.java, {SUPPORT: LIBRARY}, test=DIRECT))
        kotlin = importing("import org.junit.jupiter.api.Assertions.*", KTEST.replace("same(42", "assertEquals(42"))
        fake = "package shop\n\nfun assertEquals(expected: Int, actual: Int) {}\n"
        self.assertIn(KSUPPORT, self.refused(self.kotlin, {KSUPPORT: fake}, test=kotlin))
        # Beside an unchanged copy, a new function with the same name can still be the one that is called.
        beside = {KCOPY: KCHECKS, KSUPPORT: fake.replace("assertEquals", "same")}
        message = self.refused(self.kotlin, beside)
        self.assertIn(KSUPPORT + " declares same", message)
        self.assertIn("Remove or rename", message)
        self.assertNotIn("Copy", message)
        # An explicit import goes first, so the same function changes nothing there.
        kotlin = kotlin.replace("Assertions.*", "Assertions.assertEquals")
        self.assertNotIn(KSUPPORT, self.kotlin({KSUPPORT: fake}, test=kotlin))

    def test_a_helper_the_new_module_has_already(self):
        # The approved scope can name it. With nothing to write there is nothing to prove, but a change to it is proved.
        self.assertEqual(self.java({}, base={COPY: CHECKS}), {OLD, NEW, COPY})
        self.assertEqual(self.java({COPY: CHECKS}, base={COPY: emptied(CHECKS)}), {OLD, NEW})
        message = self.refused(self.java, {}, base={COPY: emptied(CHECKS)})
        for part in (COPY, HELPER, "already", "another name", "separate commit"):
            self.assertIn(part, message)
        # The same goes for a class with the name of one the test gets from production code or a library.
        self.assertIn("another name", self.refused(self.java, {}, test=DIRECT, base={WEB + "Assertions.java": LIBRARY}))
        # The writer can only undo its own change, so it is told that and not to rename.
        added = CHECKS.replace("        assertEquals", "        if (true) return;\n        assertEquals")
        support = "package shop;\nfinal class Support {}\n"
        for path, before, after in (
                (COPY, CHECKS, added), (SUPPORT, support, support + emptied(CHECKS).partition("\n")[2])):
            with self.subTest(path):
                message = self.refused(self.java, {path: after}, base={path: before})
                self.assertIn("Copy a helper file whole", message)
                self.assertNotIn("another name", message)
        self.assertIn("line 7", self.refused(self.java, {COPY: added}, base={COPY: CHECKS}))

    def test_kotlin_functions_the_new_module_has_already(self):
        """They can share a name with a helper. Only a missing copy shows that one of them takes its place."""
        text = """package shop

fun same(expected: String, actual: String) {}
fun check(value: String) {}
fun String.net() = 1
val amount = 1
"""
        base = {KSUPPORT: text}
        test = KTEST.replace("fun net", "fun rate").replace(
            "same(42", "check(true); listOf(1).map { amount -> amount }; same(42")
        moves = [move(at("domain", method="rate"), at("web", method="rate"))]
        self.assertIn(KCOPY, self.kotlin({KCOPY: KCHECKS}, test=test, base=base, moves=moves))
        message = self.refused(self.kotlin, {}, test=test, base=base, moves=moves)
        for part in (KSUPPORT, KHELPER, "already", "another name"):
            self.assertIn(part, message)
        # The changed copy is found wherever the package allows it, also when an overload is nearer to the test.
        self.assertIn("web/src/test/kotlin/Checks.kt", self.refused(
            self.kotlin, {"web/src/test/kotlin/Checks.kt": emptied(KCHECKS)}, test=test, base=base, moves=moves))

    def test_equal_spelling_alone_is_not_a_helper(self):
        weak, foreign = emptied(CHECKS), emptied(CHECKS).replace("package shop", "package other")
        direct = TEST.replace("Checks.same", "assertEquals")
        comment = direct.replace("    @Test", '    // Checks.same\n    String label = "Checks.same";\n    @Test')
        nested = direct.replace("    @Test", "    static class Checks { int same; }\n    Checks own;\n    @Test")
        member = direct.replace("assertEquals(42", "Order.Checks line; assertEquals(42")
        for name, test, base, copies in (
                ("comment and text", comment, {COPY: weak}, {}),
                ("nested type", nested, {COPY: weak}, {}),
                ("type inside another type", member, {COPY: weak}, {}),
                ("another package", TEST, {"web/src/test/java/other/Checks.java": foreign}, {COPY: CHECKS}),
                ("another source set", TEST, {"web/src/integrationTest/java/shop/Checks.java": weak}, {COPY: CHECKS}),
                ("a new test like one in the old module", TEST,
                 {DOMAIN + "OrderTest.java": "package shop;\nclass OrderTest { @Test void domain() {} }\n"},
                 {COPY: CHECKS, WEB + "OrderTest.java": "package shop;\nclass OrderTest { @Test void web() {} }\n"})):
            with self.subTest(name):
                self.assertIn(NEW, self.java(copies, test=test, base=base))
        support, direct = {KSUPPORT: emptied(KCHECKS)}, KTEST.replace("same(42", "assertEquals(42")
        own = "    private fun same(a: Int, b: Int) = assertEquals(a, b)\n"
        for name, test in {
                "local value": direct.replace("assertEquals(42", "val same = 42\n        assertEquals(same"),
                "named argument": direct.replace("Rate()", 'Rate(same = "net")'),
                "member of an object": direct.replace("Rate()", "Rate().same(1)"),
                "own method": KTEST.replace("}\n}\n", "}\n" + own + "}\n")}.items():
            with self.subTest(name):
                self.assertIn(KNEW, self.kotlin(support, test=test, base={
                    KHELPER: "package shop\n"}))
        private = "package shop\n\nprivate fun same(text: String) = text\n"
        copies = {KCOPY: KCHECKS, f"web/{KOTLIN}Labels.kt": private}
        self.assertIn(KCOPY, self.kotlin(copies))

    def test_every_new_place_of_a_test_is_followed_from_its_own_original(self):
        # Two modules give one module different helpers under one name.
        fee = TEST.replace("RateTest", "FeeTest")
        loose = CHECKS.replace("(expected, actual);", "(expected, actual, 99);")
        base = {DOMAIN + "FeeTest.java": fee, HELPER: CHECKS, BILLING + "RateTest.java": TEST}
        edits = {DOMAIN + "FeeTest.java": "", BILLING + "RateTest.java": "",
                 WEB + "FeeTest.java": fee, NEW: TEST, COPY: CHECKS}
        moves = [move(at("domain", "shop.FeeTest"), at("web", "shop.FeeTest")), move(at("billing"), at("web"))]
        self.assertIn(COPY, self.moved({**base, BILLING + "Checks.java": CHECKS}, edits, moves))
        self.assertIn(BILLING + "Checks.java",
                      self.refused(self.moved, {**base, BILLING + "Checks.java": loose}, edits, moves))
        # One class is split over two modules: one part keeps the original helper, the other needs a copy.
        whole = TEST.replace("}\n}\n", "}\n    @Test void zero() { Checks.same(0, 0); }\n}\n")
        zero = whole.replace("    @Test void net() { Checks.same(42, new Rate().net()); }\n", "").replace(
            "RateTest", "ZeroTest")
        moves = [move(), move(at("domain", method="zero"), at("domain", "shop.ZeroTest", "zero"))]
        edits = {OLD: "", NEW: TEST, DOMAIN + "ZeroTest.java": zero}
        base = {OLD: whole, HELPER: CHECKS}
        self.assertIn(COPY, self.moved(base, {**edits, COPY: CHECKS}, moves))
        self.assertIn("line 7", self.refused(self.moved, base, {**edits, COPY: emptied(CHECKS)}, moves))
        # A moved test can be the helper of another. It is compared by its methods, so some of them can go elsewhere.
        same = CHECKS[CHECKS.index("\n    static void same"):-2].rstrip()
        shared = whole.replace("class RateTest {", "class RateTest {" + same)
        shared, user = shared.replace("Checks.same", "same"), fee.replace("Checks.same", "RateTest.same")
        base = {OLD: shared, DOMAIN + "FeeTest.java": user}
        part = shared.replace("    @Test void zero() { same(0, 0); }\n", "")
        rest = shared.replace("    @Test void net() { same(42, new Rate().net()); }\n", "").replace(
            "class RateTest", "class ZeroTest")
        edits = {OLD: "", DOMAIN + "FeeTest.java": "", NEW: part, WEB + "ZeroTest.java": rest,
                 WEB + "FeeTest.java": user}
        moves = [move(), move(at("domain", method="zero"), at("web", "shop.ZeroTest", "zero")),
                 move(at("domain", "shop.FeeTest"), at("web", "shop.FeeTest"))]
        self.assertEqual(self.moved(base, edits, moves), set(edits))
        # A move between source sets of one module can go on using the original.
        base, place = {OLD: TEST, HELPER: CHECKS}, "domain/src/integrationTest/java/shop/"
        edits, moves = {OLD: "", place + "RateTest.java": TEST}, [move(None, at("domain", check="IT"))]
        self.assertEqual(self.moved(base, edits, moves), {*edits, HELPER})
        for changed in (place + "Checks.java", HELPER):
            with self.subTest(changed):
                self.assertIn(changed, self.refused(self.moved, base, {**edits, changed: CHECKS.replace(
                    "        assertEquals", "        if (true) return;\n        assertEquals")}, moves))

    def test_a_large_module_is_read_once_however_many_tests_move(self):
        files = {f"{DOMAIN}Case{number}Test.java": f"package shop;\nclass Case{number}Test {{}}\n"
                 for number in range(4200)}
        parse.cache_clear()
        for path in sorted(files)[:3]:
            used(path, files, lambda path: "domain")
        self.assertEqual(parse.cache_info().misses, len(files))
        # What was read is not kept after a check, whether it passes or not.
        self.java({COPY: CHECKS})
        self.assertEqual(parse.cache_info().currsize, 0)
        self.refused(self.java, {COPY: emptied(CHECKS)})
        self.assertEqual(parse.cache_info().currsize, 0)

    def test_a_helper_that_only_one_of_two_merged_test_classes_used(self):
        price = TEST.replace("RateTest", "PriceTest").replace("void net() { Checks.same", "void gross() { assertEquals")
        both = TEST.replace("RateTest", "BothTest").replace(
            "    @Test", "    @Test void gross() { assertEquals(42, new Rate().net()); }\n    @Test")
        base = {OLD: TEST, DOMAIN + "PriceTest.java": price, HELPER: CHECKS}
        edits = {OLD: "", DOMAIN + "PriceTest.java": "", WEB + "BothTest.java": both}
        moves = [move(None, at("web", "shop.BothTest")),
                 move(at("domain", "shop.PriceTest", "gross"), at("web", "shop.BothTest", "gross"))]
        self.assertIn(COPY, self.moved(base, {**edits, COPY: CHECKS}, moves))
        self.assertIn(COPY, self.moved({**base, COPY: CHECKS}, edits, moves))
        self.assertIn("line 7", self.refused(self.moved, base, {**edits, COPY: emptied(CHECKS)}, moves))
        stub = {WEB + "Rate.java": "package shop;\nclass Rate { int net() { return 42; } }\n"}
        self.assertIn("declares Rate", self.refused(self.moved, base, {**edits, COPY: CHECKS, **stub}, moves))

    def test_a_helper_from_the_test_code_of_a_third_module(self):
        base, edits = {OLD: TEST, BILLING + "Checks.java": CHECKS}, {OLD: "", NEW: TEST}
        self.assertIn(COPY, self.moved(base, {**edits, COPY: CHECKS}))
        self.assertIn(BILLING + "Checks.java", self.refused(self.moved, base, {**edits, COPY: emptied(CHECKS)}))
        # A class with the same name in another package is not the helper.
        admin = {"billing/src/main/java/admin/Checks.java": "package admin;\npublic class Checks {}\n"}
        self.assertIn(COPY, self.moved({**base, **admin}, {**edits, COPY: CHECKS}))
        # A stub there is not the original of the production class with the same name.
        production = "package shop;\nclass Rate { int net() { return 1; } }\n"
        stub = production.replace("1", "42")
        moved = {COPY: CHECKS, "web/src/main/java/shop/Rate.java": production}
        base = {BILLING + "Rate.java": stub, "domain/src/main/java/shop/Rate.java": production}
        self.assertIn(COPY, self.java(moved, base=base))
        self.assertIn(WEB + "Rate.java declares Rate",
                      self.refused(self.java, {**moved, WEB + "Rate.java": stub}, base=base))

    def test_a_copy_in_the_test_code_of_a_third_module(self):
        self.assertIn(BILLING + "Checks.java", self.java({BILLING + "Checks.java": CHECKS}))
        self.assertIn(BILLING + "Checks.java", self.refused(self.java, {BILLING + "Checks.java": emptied(CHECKS)}))
        # Each move has its own copy in its own module, also when two functions share a full name.
        fee = KTEST.replace("RateTest", "FeeTest")
        loose = (KCHECKS.replace("(expected, actual)\n", "(expected, actual, 99)\n")
                 + "\nfun both(value: Int) { same(value, value) }\n")
        base = {f"billing/{KOTLIN}FeeTest.kt": fee, f"billing/{KOTLIN}Checks.kt": loose}
        moves = [move(), move(at("billing", "shop.FeeTest"), at("billing", "shop.FeeTest", check="IT"))]
        place = "billing/src/integrationTest/kotlin/shop/"
        edits = {f"billing/{KOTLIN}FeeTest.kt": "", place + "FeeTest.kt": fee, place + "Checks.kt": loose,
                 KCOPY: KCHECKS}
        self.assertTrue(edits.keys() <= self.kotlin(edits, base=base, moves=moves))

    def test_a_helper_that_becomes_production_code_is_still_a_copy(self):
        main = "web/src/main/java/shop/"
        rate = {main + "Rate.java": "package shop;\nclass Rate { int net() { return 42; } }\n"}
        self.assertIn(NEW, self.java({**rate, main + "Checks.java": CHECKS}))
        self.assertIn(main + "Checks.java", self.refused(self.java, {**rate, main + "Checks.java": emptied(CHECKS)}))

    def test_blanks_that_git_diff_check_refuses_are_not_a_change(self):
        spaced = TEST.replace("RateTest {", "RateTest {  ") + "\n"
        original = CHECKS.replace("Checks {", "Checks { \t") + "\n\n"
        self.assertIn(COPY, self.moved(
            {OLD: spaced.replace("\n", "\r\n"), HELPER: original.replace("\n", "\r\n")},
            {OLD: "", NEW: TEST, COPY: CHECKS}))
        self.assertIn("line 6", self.refused(self.java, {COPY: CHECKS.replace("    static", "  static", 1)}))
        # In a Kotlin raw string the same blanks are part of the value.
        raw = 'package shop\n\nval TEXT = """net  \n"""\n'
        test = KTEST.replace("same(42", "same(TEXT, 42")
        base = {f"domain/{KOTLIN}Text.kt": raw, KCOPY: KCHECKS}
        self.assertIn(f"web/{KOTLIN}Text.kt", self.refused(
            self.kotlin, {f"web/{KOTLIN}Text.kt": raw.replace("net  ", "net")}, test=test, base=base))

    def test_a_copy_that_a_new_test_uses_stays_in_the_proof_on_the_original_code(self):
        inner = CHECKS.replace("class Checks", "class Inner")
        outer = "package shop;\nfinal class Checks { static void same(int a, int b) { Inner.same(a, b); } }\n"
        test, base = TEST.replace("Checks.same", "Limits.same(1, 1); Checks.same"), {
            HELPER: outer, DOMAIN + "Inner.java": inner, DOMAIN + "Limits.java": LIMITS}
        copies = {COPY: outer, WEB + "Inner.java": inner, WEB + "Limits.java": LIMITS}
        added = {WEB + "WebTest.java": "package shop;\nclass WebTest { @Test void web() { Checks.same(1, 1); } }\n"}
        self.assertEqual(self.java({**copies, **added}, test=test, base=base),
                         {OLD, NEW, WEB + "Limits.java"})


class ImpossibleMovesTest(Project):
    """The text of a moved test is given. A move that no writer could deliver is refused with its scope, and only then:
    every early refusal here is one the check of the delivered files gives as well."""

    def scoped(self, base, edits, moves=None):
        """Judge the approved scope of a proposal, before any of it is written."""
        return self.moved(base, edits, moves, check=lambda root, cfg, detail, _: validate_scope(root, cfg, detail))

    def impossible(self, base, edits, moves=None):
        self.refused(self.moved, base, edits, moves)
        return self.refused(self.scoped, base, edits, moves)

    def left_to_the_writer(self, base, edits, moves=None):
        """These edits can be delivered, so the scope is accepted."""
        self.scoped(base, edits, moves)
        self.assertTrue(self.moved(base, edits, moves))

    def test_a_test_whose_cases_come_from_elsewhere_cannot_move(self):
        for number, (annotation, call) in enumerate({
                "@DisplayName": '@DisplayName("net") @Test void net()',
                "@ParameterizedTest": "@ParameterizedTest void net()",
                "@TestFactory": "@TestFactory void net()",
                "@TestTemplate": "@org.junit.jupiter.api.TestTemplate void net()"}.items()):
            test = importing("\n" * number, TEST.replace("@Test void net()", call))
            with self.subTest(annotation):
                message = self.impossible({OLD: test}, {OLD: "", NEW: test})
                for part in (f"{OLD}: line {test[:test.index(call)].count(chr(10)) + 1} has {annotation}",
                             "separate commit", "where it is"):
                    self.assertIn(part, message)
        # The same words in a comment or a text say nothing about the test.
        test = importing("// @DisplayName", TEST.replace("42", '"@TestFactory".length()'))
        self.left_to_the_writer({OLD: test, HELPER: CHECKS}, {OLD: "", NEW: test, COPY: CHECKS})

    def test_a_test_that_cannot_be_told_from_the_code_around_it_cannot_move(self):
        twice = TEST.replace("    @Test", "    @Test void net(TestInfo info) {}\n    @Test")
        public = KTEST.replace("\n}\n", "\n    fun rate() = 42\n}\n")
        for old, new, test in ((OLD, NEW, twice), (KOLD, KNEW, public), (OLD, NEW, CHECKS)):
            with self.subTest(test):
                message = self.impossible({old: test}, {old: "", new: test})
                self.assertIn(old, message)
                self.assertIn("where it is", message)

    def test_each_test_method_in_a_moved_file_needs_a_move_of_its_own(self):
        test = TEST.replace(
            "    @Test", "    @Test void zero() {}\n    @Nested class Fees { @Test void none() {} }\n    @Test")
        edits = {OLD: "", NEW: test}
        message = self.impossible({OLD: test}, edits)
        self.assertIn(f"{OLD}: no move for shop.RateTest$Fees.none, shop.RateTest.zero", message)
        message = self.impossible({OLD: TEST}, {OLD: "", NEW: TEST}, [move(), move(at("domain", method="gross"),
                                                                                    at("web", method="gross"))])
        self.assertIn(f"{OLD}: no test method shop.RateTest.gross", message)
        # The folder is not always the package, so the names are written in full.
        message = self.impossible({OLD: TEST}, {OLD: "", NEW: TEST}, [move(at("domain", "acme.shop.RateTest"))])
        self.assertIn(f"{OLD}: no move for shop.RateTest.net; {OLD}: no test method acme.shop.RateTest.net", message)
        quoted = KTEST.replace("}\n}\n", "}\n    @Test\n    fun `red \x1b[31mline`() {}\n}\n")
        message = self.impossible({KOLD: quoted}, {KOLD: "", KNEW: quoted})
        self.assertIn("no move for shop.RateTest.red [31mline.", message)
        nested = "shop.RateTest$Fees"
        self.left_to_the_writer({OLD: test, HELPER: CHECKS}, {**edits, COPY: CHECKS}, [
            move(), move(at("domain", method="zero"), at("web", method="zero")),
            move(at("domain", nested, "none"), at("web", nested, "none"))])

    def test_a_moved_test_keeps_its_method_name_and_language(self):
        renamed = TEST.replace("void net()", "void amount()")
        message = self.impossible({OLD: TEST}, {OLD: "", NEW: renamed}, [move(None, at("web", method="amount"))])
        self.assertIn("shop.RateTest.net cannot become shop.RateTest.amount", message)
        message = self.refused(self.scoped, {OLD: TEST}, {OLD: "", KNEW: KTEST})
        self.assertIn(f"{OLD} cannot become {KNEW}", message)
        # The module, the package, the class and the number of copies are free.
        other = TEST.replace("package shop;", "package shop.web;").replace("RateTest", "WebRateTest")
        self.left_to_the_writer({OLD: DIRECT}, {OLD: "", NEW: DIRECT, BILLING + "RateTest.java": DIRECT},
                                [move(None, at("web"), at("billing"))])
        self.left_to_the_writer({OLD: TEST}, {OLD: "", WEB + "web/WebRateTest.java": other},
                                [move(None, at("web", "shop.web.WebRateTest"))])

    def test_two_tests_cannot_have_one_destination(self):
        second, copy = (f"{place}FeeTest.java" for place in (DOMAIN, WEB))
        fee = TEST.replace("RateTest", "FeeTest")
        base, edits = {OLD: TEST, second: fee}, {OLD: "", second: "", NEW: TEST, copy: fee}
        straight = [move(at("domain", name, check=check), at("web", name, check=check))
                    for check in ("ALL", "NEXT") for name in ("shop.RateTest", "shop.FeeTest")]
        self.left_to_the_writer(base, edits, straight)
        swapped = [*straight[:2], *(move(one["from"], *other["to"])
                                    for one, other in zip(straight[2:], straight[:1:-1]))]
        message = self.impossible(base, edits, swapped)
        for path in (NEW, copy):
            self.assertIn(f"net in {second} and net in {OLD} cannot both become net in {path}", message)
        # Classes with one name in two modules cannot become one, even when each has a check of its own.
        other = BILLING + "RateTest.java"
        message = self.impossible({OLD: TEST, other: TEST}, {OLD: "", other: "", NEW: TEST}, [
            move(at("domain", check="ALL"), at("web", check="ALL")),
            move(at("billing", check="NEXT"), at("web", check="NEXT"))])
        self.assertIn(f"net in {other} and net in {OLD} cannot both become net in {NEW}", message)
        # One file cannot have two tests with one method name either, not even when one is in a nested class.
        both, deep = WEB + "BothTest.java", "    @Nested class Deep {\n    }\n}\n"
        plain = DIRECT.replace("}\n}\n", "}\n" + deep)
        nested = DIRECT.replace("    @Test", "    @Nested class Deep {\n    @Test").replace("}\n}\n", "}\n    }\n}\n")
        merged = plain.replace(
            "Deep {\n", "Deep {\n    @Test void net() { Assertions.assertEquals(42, new Rate().net()); }\n")
        message = self.impossible(
            {OLD: plain, second: nested.replace("RateTest", "FeeTest")},
            {OLD: "", second: "", both: merged.replace("RateTest", "BothTest")},
            [move(None, at("web", "shop.BothTest")),
             move(at("domain", "shop.FeeTest$Deep"), at("web", "shop.BothTest$Deep"))])
        self.assertIn(f"net in {second} and net in {OLD} cannot both become net in {both}", message)

    def test_classes_with_different_code_around_their_tests_cannot_become_one(self):
        price, both = DOMAIN + "PriceTest.java", WEB + "BothTest.java"
        gross = DIRECT.replace("RateTest", "PriceTest").replace("net()", "gross()", 1)
        merged = DIRECT.replace("RateTest", "BothTest").replace(
            "    @Test", "    @Test void gross() { Assertions.assertEquals(42, new Rate().net()); }\n    @Test")
        moves = [move(None, at("web", "shop.BothTest")),
                 move(at("domain", "shop.PriceTest", "gross"), at("web", "shop.BothTest", "gross"))]
        edits = {OLD: "", price: "", both: merged}
        self.left_to_the_writer({OLD: DIRECT, price: gross}, edits, moves)
        message = self.impossible({OLD: DIRECT, price: importing("import java.util.*;", gross.replace(
            "class PriceTest", "class RateTest")).replace("class RateTest", "class PriceTest")}, edits, moves)
        for part in (OLD, price, both):
            self.assertIn(part, message)

    def test_everything_that_is_wrong_with_the_moves_is_named_at_once(self):
        names = [f"Case{number}Test" for number in range(12)]
        base = {f"{DOMAIN}{name}.java": TEST.replace("RateTest", name).replace("@Test", '@DisplayName("a") @Test')
                for name in names}
        edits = {**dict.fromkeys(base, ""), **{path.replace("domain", "web", 1): text for path, text in base.items()}}
        moves = [move(at("domain", f"shop.{name}"), at("web", f"shop.{name}")) for name in names]
        message = self.impossible(base, edits, moves)
        self.assertEqual(message.count("@DisplayName"), 10)
        self.assertIn("; 2 more", message)
        self.assertEqual(message.count("separate commit"), 1)

    def test_another_class_with_the_name_of_a_helper_is_known_before_the_move(self):
        loose = CHECKS.replace("(expected, actual);", "(expected, actual, 99);")
        added = loose.replace("final class", "// The same checks as in domain.\nfinal class")
        outer = "package shop;\nfinal class Checks { static void same(int a, int b) { Inner.same(a, b); } }\n"
        inner, stub = CHECKS.replace("Checks", "Inner"), "package shop;\nclass Rate { int net() { return 42; } }\n"
        none = "    static void none() {\n    }\n"
        both = CHECKS.replace("    static void same", none + "    static void same")
        edits = {OLD: "", NEW: TEST}
        for name, base, changes, taken in (
                ("not in the scope", {COPY: loose}, {}, COPY),
                ("in the scope, where a writer can only add lines", {COPY: loose}, {COPY: added}, COPY),
                ("the same lines in another order",
                 {HELPER: both, COPY: CHECKS.replace("    }\n}", "    }\n" + none + "}")}, {}, COPY),
                ("in another file", {SUPPORT: loose}, {COPY: CHECKS}, SUPPORT),
                ("a stub of a production class", {WEB + "Rate.java": stub}, {COPY: CHECKS}, WEB + "Rate.java"),
                ("used by a helper that is there already", {
                    HELPER: outer, COPY: outer, DOMAIN + "Inner.java": inner,
                    WEB + "Inner.java": loose.replace("Checks", "Inner")}, {}, WEB + "Inner.java")):
            with self.subTest(name):
                message = self.impossible({OLD: TEST, HELPER: CHECKS, **base}, {**edits, **changes})
                for part in (taken, "already", "another name", "separate commit", "leave the tests where they are"):
                    self.assertIn(part, message)
        # Only some of the tests in a class can use the helper, and it can be joined by those of another class.
        zero = "    @Test void zero() { assertEquals(0, 0); }\n"
        whole, rest = TEST.replace("}\n}\n", "}\n" + zero + "}\n"), TEST[:TEST.index("    @Test")] + zero + "}\n"
        base = {OLD: whole, HELPER: CHECKS, COPY: loose}
        self.assertIn(COPY, self.impossible(base, {**edits, BILLING + "RateTest.java": rest}, [
            move(), move(at("domain", method="zero"), at("billing", method="zero"))]))
        self.assertIn(COPY, self.impossible(
            {**base, OLD: TEST, DOMAIN + "ZeroTest.java": rest.replace("RateTest", "ZeroTest")},
            {OLD: "", DOMAIN + "ZeroTest.java": "", NEW: whole},
            [move(), move(at("domain", "shop.ZeroTest", "zero"), at("web", method="zero"))]))
        # An import with the package leads to one class, also when the test itself changes package.
        test = importing("import support.Checks;")
        original, copy = (f"{module}/src/test/java/support/Checks.java" for module in ("domain", "web"))
        base = {OLD: test, original: CHECKS.replace("shop", "support"), copy: loose.replace("shop", "support")}
        self.assertIn(copy, self.impossible(base, {OLD: "", NEW: test}))
        self.assertIn(copy, self.impossible(
            base, {OLD: "", WEB + "web/RateTest.java": test.replace("package shop", "package shop.web")},
            [move(None, at("web", "shop.web.RateTest"))]))
        checks = "package shop\n\nobject Checks { fun same(a: Int, b: Int) { assertEquals(a, b) } }\n"
        test, other = KTEST.replace("same(42", "Checks.same(42"), checks.replace("(a, b) }", "(a, b, 9) }")
        self.assertIn(KCOPY, self.impossible({KOLD: test, KHELPER: checks, KCOPY: other}, {KOLD: "", KNEW: test}))

    def test_a_helper_that_can_still_become_right_is_left_to_the_writer(self):
        loose, edits = CHECKS.replace("(expected, actual);", "(expected, actual, 99);"), {OLD: "", NEW: TEST}
        whole = TEST.replace("}\n}\n", "}\n    @Test void zero() { assertEquals(0, 0); }\n}\n")
        zero = whole.replace("    @Test void net() { Checks.same(42, new Rate().net()); }\n", "")
        elsewhere = [move(None, at("billing")), move(at("domain", method="zero"), at("web", method="zero"))]
        support, wild = CHECKS.replace("package shop", "package support"), importing("import support.*;")
        for name, base, changes, moves in (
                ("lines can be added to it", {COPY: emptied(CHECKS)}, {COPY: CHECKS}, None),
                ("the same helper is there", {COPY: CHECKS}, {}, None),
                ("a copy nearer to the test", {"web/src/integrationTest/java/shop/Checks.java": loose},
                 {COPY: CHECKS}, None),
                ("a copy in the package of the test goes before a wildcard import",
                 {OLD: wild, "domain/src/test/java/support/Checks.java": support,
                  "web/src/test/java/support/Checks.java": loose.replace("package shop", "package support")},
                 {NEW: wild, COPY: CHECKS}, None),
                ("only the test that goes elsewhere used it", {OLD: whole, COPY: loose},
                 {NEW: zero, BILLING + "RateTest.java": TEST, BILLING + "Checks.java": CHECKS}, elsewhere)):
            with self.subTest(name):
                self.left_to_the_writer({OLD: TEST, HELPER: CHECKS, **base}, {**edits, **changes}, moves)
        # A Kotlin function can share its name with another one. Only the delivered copy tells them apart.
        overload = "package shop\n\nfun same(expected: String, actual: String) {}\n"
        self.left_to_the_writer({KOLD: KTEST, KHELPER: KCHECKS, KSUPPORT: overload},
                                {KOLD: "", KNEW: KTEST, KCOPY: KCHECKS})


if __name__ == "__main__":
    unittest.main()
