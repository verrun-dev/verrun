"""F072: a test writer cannot switch off an existing Python test by adding lines.

Every existing line can be kept and a test still be gone: a second definition of a name in the same class or module
replaces the first without a message, and so does an assignment, an import or a del of that name. The check reads
the text with the standard library's ast module only. The whole route runs on the Python fixture of
test_python_project with fake models and the real checks. No value here is credential-shaped.
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_python_project as base
from verrun.rules import replaced_test

MARK = "[F072 regression]"
FILE = "tests/test_calc.py"
SOURCE = ("import unittest\n\n\n"
          "def test_plain():\n    assert True\n\n\n"
          "async def test_later():\n    assert True\n\n\n"
          "def helper():\n    return 1\n\n\n"
          "class CalcTest(unittest.TestCase):\n"
          "    class Inner(unittest.TestCase):\n"
          "        def test_inner(self):\n            self.assertTrue(True)\n\n"
          "    def test_double(self):\n        self.assertEqual(2 * 3, 6)\n")
METHOD = "\n    def {name}(self):\n        self.assertEqual(2 * 4, 8)\n"


def member(text, indent="    "):
    """Lines added to the class CalcTest, which ends the file."""
    return "\n" + "".join(indent + line + "\n" if line else "\n" for line in text.split("\n"))


class Judged(unittest.TestCase):
    def refused(self, added, phrase, source=SOURCE):
        problem = replaced_test(FILE, source, source + added)
        self.assertIsNotNone(problem, f"{MARK} accepted, and the earlier test is gone:\n{added}")
        self.assertIn(phrase, problem, f"{MARK} the refusal names the name, the class and the file")
        self.assertIn(f"of {FILE}", problem, MARK)

    def accepted(self, added, source=SOURCE):
        self.assertIsNone(replaced_test(FILE, source, source + added), f"{MARK} refused:\n{added}")


class RepeatedDefinitionTest(Judged):
    def test_a_second_method_of_the_same_name_is_refused(self):
        self.refused(METHOD.format(name="test_double"), f"defines test_double again in CalcTest of {FILE}")

    def test_an_async_method_and_an_async_function_are_refused(self):
        self.refused(member("async def test_double(self):\n    pass"), "defines test_double again in CalcTest")
        self.refused("\n\nasync def test_later():\n    assert False\n", "defines test_later again in the module")
        self.refused("\n\ndef test_plain():\n    assert False\n", "defines test_plain again in the module")

    def test_a_method_of_a_nested_class_is_named_with_its_classes(self):
        self.refused("\n\n\nclass Other(unittest.TestCase):\n    class Deep(unittest.TestCase):\n"
                     "        def test_x(self):\n            pass\n\n        def test_x(self):\n            pass\n",
                     "defines test_x again in Other.Deep")

    def test_a_class_defined_again_is_refused(self):
        self.refused("\n\n\nclass CalcTest(unittest.TestCase):\n    def test_other(self):\n        pass\n",
                     "defines CalcTest again in the module")

    def test_a_new_file_that_defines_a_test_twice_is_refused(self):
        twice = "import unittest\n\n\nclass T(unittest.TestCase):" + METHOD.format(name="test_a") * 2
        self.assertIn("defines test_a again in T", replaced_test("tests/test_new.py", "", twice) or "", MARK)

    def test_a_repeat_inside_any_compound_statement_is_refused(self):
        cases = {"if": "if True:\n    def test_double(self):\n        pass",
                 "else": "if False:\n    pass\nelse:\n    def test_double(self):\n        pass",
                 "try": "try:\n    def test_double(self):\n        pass\nfinally:\n    pass",
                 "except": "try:\n    pass\nexcept Exception:\n    def test_double(self):\n        pass",
                 "try else": "try:\n    pass\nexcept Exception:\n    pass\nelse:\n    def test_double(self):\n        pass",
                 "finally": "try:\n    pass\nfinally:\n    def test_double(self):\n        pass",
                 "for": "for _ in (1,):\n    def test_double(self):\n        pass",
                 "while": "while True:\n    def test_double(self):\n        pass\n    break",
                 "with": "with open(__file__):\n    def test_double(self):\n        pass",
                 "match": "match 1:\n    case 1:\n        def test_double(self):\n            pass",
                 "nested": "if True:\n    for _ in (1,):\n        def test_double(self):\n            pass"}
        for name, text in cases.items():
            with self.subTest(name):
                self.refused(member(text), "defines test_double again in CalcTest")

    def test_a_branch_before_a_direct_definition_is_a_repeat_too(self):
        new = ("\n\n\nclass T(unittest.TestCase):\n    if True:\n        def test_a(self):\n            pass\n\n"
               "    def test_a(self):\n        pass\n")
        self.refused(new, "defines test_a again in T")

    def test_definitions_in_branches_alone_are_alternatives(self):
        self.accepted("\n\n\nif True:\n    def test_either():\n        pass\nelse:\n    def test_either():\n        pass\n")
        self.accepted("\n\n\ntry:\n    def helper_two():\n        pass\nexcept ImportError:\n    def helper_two():\n        pass\n")
        self.accepted("\n\n\nif True:\n    class TestEither(unittest.TestCase):\n        pass\nelse:\n"
                      "    class TestEither(unittest.TestCase):\n        pass\n")

    def test_what_the_approved_source_already_repeated_is_not_refused(self):
        twice = SOURCE + "\n\ndef helper():\n    return 2\n"
        self.accepted("\n\ndef helper():\n    return 3\n", source=twice)
        self.refused("\n\ndef helper():\n    return 2\n", "defines helper again in the module")
        tests_twice = SOURCE + METHOD.format(name="test_double")
        self.accepted(METHOD.format(name="test_new"), source=tests_twice)
        self.refused(METHOD.format(name="test_double"), "defines test_double again in CalcTest", source=tests_twice)

    def test_a_new_test_and_a_property_with_its_setter_are_accepted(self):
        self.accepted(METHOD.format(name="test_adds"))
        self.accepted("\n\n\nclass Box:\n    @property\n    def value(self):\n        return 1\n\n"
                      "    @value.setter\n    def value(self, new):\n        pass\n")
        self.refused(member("@test_double.setter\ndef test_double(self):\n    pass"),
                     "defines test_double again in CalcTest")

    def test_the_body_of_a_function_is_not_read(self):
        self.accepted(member("def test_adds(self):\n    test_double = 1\n    def test_double():\n        pass\n"
                             "    del test_double"))


class RemovedNameTest(Judged):
    def test_an_assignment_to_a_test_is_refused(self):
        for text in ("test_double = None", "test_double: object = None", "test_double += 1",
                     "test_double, other = None, 1", "[first, *test_double] = 1, 2", "other = test_double = None"):
            with self.subTest(text):
                self.refused(member(text), "removes test_double by an assignment in CalcTest")

    def test_a_deletion_of_a_test_is_refused(self):
        self.refused(member("del test_double"), "removes test_double by a deletion in CalcTest")
        self.refused("\n\ndel test_plain, helper\n", "removes test_plain by a deletion in the module")
        self.refused("\n\ndel test_later\n", "removes test_later by a deletion in the module")

    def test_a_removal_inside_a_compound_statement_is_refused(self):
        self.refused(member("if True:\n    test_double = None"), "removes test_double by an assignment in CalcTest")
        self.refused(member("try:\n    pass\nfinally:\n    del test_double"), "removes test_double by a deletion in CalcTest")
        self.refused(member("match 1:\n    case _:\n        test_double = None"), "removes test_double by an assignment")
        self.refused("\n\n\nwith open(__file__):\n    test_plain = None\n", "removes test_plain by an assignment in the module")

    def test_a_class_that_holds_tests_cannot_be_taken_away(self):
        self.refused("\n\nCalcTest = None\n", "removes CalcTest by an assignment in the module")
        self.refused("\n\ndel CalcTest\n", "removes CalcTest by a deletion in the module")
        self.refused(member("Inner = None"), "removes Inner by an assignment in CalcTest")

    def test_a_test_is_not_taken_away_through_its_class(self):
        self.refused("\n\nCalcTest.test_double = None\n", "removes test_double by an assignment in CalcTest")
        self.refused("\n\ndel CalcTest.test_double\n", "removes test_double by a deletion in CalcTest")
        self.refused("\n\ndel CalcTest.Inner.test_inner\n", "removes test_inner by a deletion in CalcTest.Inner")

    def test_an_import_that_takes_the_name_of_a_test_is_refused(self):
        self.refused("\n\nfrom os import path as test_plain\n", "removes test_plain by an import in the module")
        self.refused("\n\nimport os as CalcTest\n", "removes CalcTest by an import in the module")

    def test_what_takes_no_test_of_the_approved_source_away_is_accepted(self):
        self.accepted("\n\nhelper = None\n")  # no test and no class that holds one
        self.accepted("\n\nLIMIT = 3\nimport os\n")
        self.accepted(member("test_double: object"))  # an annotation alone binds nothing
        self.accepted(METHOD.format(name="test_new") + member("test_new = None"))  # the proposal's own test

    def test_a_removal_the_approved_source_already_made_is_kept(self):
        gone = SOURCE + "\n\ntest_plain = None\n"
        self.accepted("\n\nLIMIT = 3\n", source=gone)
        self.refused("\n\ntest_plain = None\n", "removes test_plain by an assignment", source=gone)


class OutsideTheRuleTest(Judged):
    def test_a_proposal_that_cannot_be_parsed_is_left_to_red(self):
        self.accepted("\n\ndef broken(:\n    pass\n")
        self.accepted("\n\ndef test_plain():\n    pass\n\x00")

    def test_an_approved_source_that_cannot_be_parsed_counts_as_empty(self):
        self.assertIsNone(replaced_test(FILE, "def broken(:\n", "def test_a():\n    pass\n"), MARK)
        self.assertIn("defines test_a again", replaced_test(FILE, "def broken(:\n",
                                                            "def test_a():\n    pass\n" * 2) or "", MARK)

    def test_nothing_of_the_file_is_run(self):
        ran = Path(self._testMethodName + ".ran")
        self.addCleanup(lambda: ran.unlink(missing_ok=True))
        self.accepted(f"\n\nopen({str(ran)!r}, 'w').close()\n")
        self.assertFalse(ran.exists(), f"{MARK} the file was read as text and not run")


class WholeRouteTest(base.PythonProject):
    """The task of the Python fixture, with a test writer that adds a second test_double."""

    def run_task(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        return self.cli("run", "F001")

    def test_a_second_test_double_is_refused_before_red_and_the_test_writer_is_told_why(self):
        self.models.added_test = (f'\n    def test_double(self):\n        self.assertEqual(add(2, 2), 4, "{base.MARKER} sum")\n')
        code, output = self.run_task()
        self.assertEqual(self.records, [], f"{MARK} no check ran on a proposal that removes a test:\n{output}")
        self.assertNotIn("implement", self.models.stages, f"{MARK} no developer is asked")
        self.assertGreater(self.models.stages.count("tests"), 1, f"{MARK} the proposal went back to the test writer")
        prompt = self.models.prompts["tests"]
        self.assertIn("Your previous test proposal was rejected", prompt, MARK)
        self.assertIn(f"defines test_double again in CalcTest of {base.TEST}", prompt, f"{MARK} and it is told why")
        self.assertNotEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.git("status", "--porcelain"), "", f"{MARK} the owner's checkout is untouched")

    def test_a_test_with_its_own_name_goes_to_red_as_before(self):
        code, output = self.run_task()
        self.assertEqual(self.gates()[:1], [("TEST-RED", True)], f"{MARK} a new test is still accepted:\n{output}")
        self.assertNotIn("again in", output, MARK)


if __name__ == "__main__":
    unittest.main()
