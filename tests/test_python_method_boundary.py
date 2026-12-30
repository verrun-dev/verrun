"""The proof that new Python tests ran is one module, reached under the names it always had.

verification.python_methods holds the rules and the saved format. feature_evidence gives the same functions again,
for the workflow and for older tests. No build and no model: every inventory is written here.
"""
import inspect
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SOURCE)

from verrun import feature_evidence
from verrun.evidence.inventory import MethodId
from verrun.kernel import Blocked
from verrun.verification import python_methods

RATE, CART, TAX = "tests/test_rate.py", "shop/tests/test_cart.py", "shop/tests/test_tax.py"
CASE = "import unittest\nclass Rate(unittest.TestCase):\n    def test_new(self): pass\n"
OTHER = "    def test_other(self): pass\n"
NOT_CONFIRMED = "MISSING_EVIDENCE: GREEN did not confirm a new test method in {}: {}"
SIGNATURES = {
    "new_python_tests": "(manifest, edits)",
    "check_python_methods": "(root, manifest, edits, baseline, candidate, updates=(), *, evidence=None)",
    "record_python_proof": "(evidence, proof)",
    "verify_python_proof": "(evidence, root, manifest, edits, updates=(), *, written=None)",
}
# Written by the engine at 44d9b3a, before the proof had a module of its own, from the inventories below.
SAVED = {
    "added_bare_method_hashes": ["60fa20a620b208eeac10f5f7cd0d87fb554d9c20dbac6a792fa38ab92e91c779"] * 2,
    "added_dotted_method_hashes": ["76d5bf27f83e0020607a9268a5af2dd276c11527095cdc0e19ba76b010e21f22",
                                   "adbd996401adaa38aa00ea42d503ade1fd3e611abda87a8a30bb4de794de2cf0"],
    "added_dotted_owner_hashes": ["6d0fa9c4c2f8f84575a92fc8a4dd2dc247149704ec46c6473d7d7ddf4bef0166",
                                  "c58a593972f9735951e9796e3f2d1225380cbdc2254d442b2876e6287ccd8c8c"],
    "added_origin_hashes": ["f0bcba181076f3800bb220b629574db4f955f2010ef3b16c133aa927b5f7d35e"],
    "added_origin_path_hashes": ["db93a4d89453a9c79262379a94a9932524e397a92e4c3b22854a5d70f68058ff"],
    "current_origin_hashes": ["87c17a21404c70247f4e7aba8e67124eea365aaaf1e5e4e9f0195a7a31feb50d",
                              "f0bcba181076f3800bb220b629574db4f955f2010ef3b16c133aa927b5f7d35e"],
    "has_dotted_owners": True,
    "has_origins": True,
    "native": True,
    "owner_hashes": ["afab0cd38e1da960610f109622c067c5d7bf10ab3437dbd995a551c5bc32fb88"],
    "version": 1,
}
BASELINE = {"CHECK-tests": {MethodId("", RATE, "Rate.test_old"): 1,
                            MethodId("shop", "tests.test_cart.TestCart", "test_old"): 1}}
CANDIDATE = {"CHECK-tests": {MethodId("", RATE, "Rate.test_old"): 1, MethodId("", RATE, "Rate.test_new"): 2,
                             MethodId("shop", "tests.test_cart.TestCart", "test_old"): 1,
                             MethodId("shop", "tests.test_cart.TestCart", "test_new"): 1,
                             MethodId("shop", "tests.test_tax.TestTax", "test_new"): 1}}


class PythonMethodBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.proof = self.root / python_methods.PYTHON_PROOF

    def test_the_former_names_give_the_same_functions_with_unchanged_signatures(self):
        for name, signature in SIGNATURES.items():
            with self.subTest(name=name):
                function = getattr(python_methods, name)
                self.assertIs(getattr(feature_evidence, name), function)
                self.assertEqual(str(inspect.signature(function)), signature)
        self.assertEqual(feature_evidence.PYTHON_PROOF, "baseline-inventory/python-methods.json")

    def test_no_technology_module_is_loaded_before_a_task_has_python_tests(self):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); from verrun.verification import python_methods; "
                  "print([name for name in sys.modules if name.startswith('verrun.technologies.')])")
        done = subprocess.run([sys.executable, "-IB", "-c", script, SOURCE], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"), done.stderr)

    def test_a_task_saved_before_the_move_keeps_its_proof_and_a_new_one_is_written_in_the_same_bytes(self):
        python_methods.check_python_methods(self.root, {}, {RATE: CASE}, BASELINE, CANDIDATE, evidence=self.root)
        saved = json.dumps(SAVED, sort_keys=True).encode()
        self.assertEqual(self.proof.read_bytes(), saved)
        self.proof.write_bytes(saved)
        feature_evidence.verify_python_proof(self.root, self.root, {}, {RATE: CASE})
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*Rate.test_other"):
            feature_evidence.verify_python_proof(self.root, self.root, {}, {
                RATE: CASE + "    def test_other(self): pass\n"})


class PythonMethodRulesTest(unittest.TestCase):
    """What proves that a new or changed test ran. A fresh build and a replay of its saved proof agree each time."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.proof = self.root / python_methods.PYTHON_PROOF

    def refusal(self, edits, *reported, before=(), manifest=None, updates=()):
        """What the change is refused with when the candidate reported these methods, or None when it is accepted."""
        manifest = manifest or {}
        inventories = [{"CHECK-tests": {MethodId(*method): 1 for method in methods}} for methods in (before, reported)]
        python_methods.check_python_methods(self.root, {}, {}, *inventories, evidence=self.root)  # saves the proof
        answers = []
        for check in (lambda: python_methods.check_python_methods(self.root, manifest, edits, *inventories, updates),
                      lambda: python_methods.verify_python_proof(self.root, self.root, manifest, edits, updates)):
            try:
                check()
                answers.append(None)
            except Blocked as error:
                answers.append(str(error))
        self.assertEqual(*answers)
        return answers[0]

    def existing(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)
        return {path: {"kind": "F"}}

    def test_each_way_of_reporting_a_test_proves_that_test_and_no_other(self):
        path = "services/" + CART
        for form, module, owner, name in (
                ("file and class", "", path, "Rate.{}"),
                ("file and class in a module", "services/shop", "tests/test_cart.py", "Rate.{}"),
                ("class", "", "services.shop.tests.test_cart.Rate", "{}"),
                ("class in a module", "services/shop", "tests.test_cart.Rate", "{}"),
                ("Python module from a nested root", "", "tests.test_cart", "{}"),
                ("name of the class only", "", "Rate", "{}"),
                ("no owner", "", "", "{}")):
            new, other = ((module, owner, name.format(method)) for method in ("test_new", "test_other"))
            with self.subTest(form=form):
                self.assertIsNone(self.refusal({path: CASE}, new))
                self.assertIsNone(self.refusal({path: CASE + OTHER}, new, other))
                missing = NOT_CONFIRMED.format(path, "Rate.test_other")
                self.assertEqual(self.refusal({path: CASE + OTHER}, new), missing)
                # A test that already ran on the original is no proof of a new one.
                self.assertEqual(self.refusal({path: CASE + OTHER}, new, other, before=[other]), missing)

    def test_a_second_class_in_a_confirmed_file_needs_its_own_result(self):
        two = CASE + "class Tax(unittest.TestCase):\n    def test_tax(self): pass\n"
        self.assertEqual(self.refusal({RATE: two}, ("", RATE, "Rate.test_new"), ("", CART, "test_cart")),
                         NOT_CONFIRMED.format(RATE, "Tax.test_tax"))

    def test_a_class_the_report_names_owes_all_its_new_tests_although_its_base_is_unknown(self):
        manifest, ran = self.existing(RATE, "value = 1\n"), ("", RATE, "Rate.test_new")
        case = "from vendor import Base\nclass Rate(Base):\n    def test_new(self): pass\n"
        self.assertIsNone(self.refusal({RATE: case}, ran, manifest=manifest))
        self.assertEqual(self.refusal({RATE: case + OTHER}, ran, manifest=manifest),
                         NOT_CONFIRMED.format(RATE, "Rate.test_other"))

    def test_a_report_with_files_and_no_class_proves_functions_by_name_and_classes_by_file(self):
        function, ran = "def test_new(): pass\n", ("", RATE, "test_new")
        self.assertIsNone(self.refusal({RATE: function}, ran))
        self.assertEqual(self.refusal({RATE: function + "def test_other(): pass\n"}, ran),
                         NOT_CONFIRMED.format(RATE, "test_other"))
        self.assertEqual(self.refusal({RATE: function}, ("", TAX, "test_new")), NOT_CONFIRMED.format(RATE, "test_new"))
        self.assertIsNone(self.refusal({RATE: CASE + OTHER}, ran))
        self.assertEqual(self.refusal({RATE: CASE, TAX: CASE}, ("", TAX, "test_new")),
                         f"MISSING_EVIDENCE: GREEN did not confirm any executed new test in {RATE}. "
                         "Check test discovery, base classes and runner patterns.")
        # The original did name the class, so its methods are known by name.
        self.assertEqual(self.refusal({RATE: CASE}, ran, before=[("", RATE, "Rate.test_old")]),
                         NOT_CONFIRMED.format(RATE, "Rate.test_new"))

    def test_one_result_never_proves_tests_in_two_files(self):
        edits = {f"{folder}/{RATE}": CASE for folder in "daceb"}
        for form, owner in (("class", "tests.test_rate.Rate"), ("Python module", "tests.test_rate"), ("no owner", "")):
            with self.subTest(form=form):
                self.assertEqual(self.refusal(edits, ("", owner, "test_new")),
                                 "MISSING_EVIDENCE: GREEN report cannot distinguish "
                                 f"a/{RATE}:Rate.test_new from b/{RATE}:Rate.test_new")

    def test_a_result_without_its_class_is_no_proof_once_a_class_has_been_reported(self):
        named, bare = ("", "tests.test_rate.Rate", "test_new"), ("", "Rate", "test_new")
        elsewhere, function = ("", "tests.test_old.Old", "test_old"), ("", "tests.test_rate", "test_other")
        for before, reported in (([elsewhere], [bare]), ([], [bare, elsewhere])):
            with self.subTest(before=before):
                self.assertEqual(self.refusal({RATE: CASE}, *reported, before=before),
                                 NOT_CONFIRMED.format(RATE, "Rate.test_new"))
        self.assertEqual(self.refusal({RATE: CASE + OTHER}, named, function),
                         NOT_CONFIRMED.format(RATE, "Rate.test_other"))
        self.assertIsNone(self.refusal({RATE: CASE + "def test_other(): pass\n"}, named, function))

    def test_a_module_reported_without_its_folder_still_proves_its_own_tests_only(self):
        own, foreign = ("", "test_rate", "test_new"), ("", "test_cart", "test_other")
        self.assertIsNone(self.refusal({RATE: "def test_new(): pass\n"}, own, foreign))
        self.assertEqual(self.refusal({RATE: "def test_new(): pass\ndef test_other(): pass\n"}, own, foreign),
                         NOT_CONFIRMED.format(RATE, "test_other"))

    def test_a_change_needs_proof_of_the_tests_it_adds_only(self):
        manifest = self.existing(RATE, CASE)
        self.assertIsNone(self.refusal({RATE: CASE + OTHER}, ("", RATE, "Rate.test_other"), manifest=manifest))
        self.assertEqual(self.refusal({RATE: CASE + OTHER}, ("", RATE, "Rate.test_other")),
                         NOT_CONFIRMED.format(RATE, "Rate.test_new"))
        for text in (CASE + "    def helper(self): pass\n", CASE + "if CI:\n    def test_other(): pass\n",
                     "def broken(:\n"):
            with self.subTest(text=text):
                self.assertIsNone(self.refusal({RATE: text}, manifest=manifest))
        # The first missing test by name is the one the person reads about.
        added = "".join(f"    def test_{name}(self): pass\n" for name in "dbace")
        self.assertEqual(self.refusal({RATE: CASE + added}, manifest=manifest),
                         NOT_CONFIRMED.format(RATE, "Rate.test_a"))

    def test_a_base_class_is_read_from_the_change_or_the_approved_project_only(self):
        shapes, base = "tests/shapes.py", "import unittest\nclass Shape(unittest.TestCase): pass\n"
        case = CASE + "from tests.shapes import Shape\nclass Circle(Shape):\n    def test_round(self): pass\n"
        ran, missing = ("", RATE, "Rate.test_new"), NOT_CONFIRMED.format(RATE, "Circle.test_round")
        self.assertEqual(self.refusal({RATE: case, shapes: base}, ran), missing)
        manifest = self.existing(shapes, base)
        self.assertEqual(self.refusal({RATE: case}, ran, manifest=manifest), missing)
        self.assertIsNone(self.refusal({RATE: case, shapes: "class Shape: pass\n"}, ran, manifest=manifest))
        self.assertIsNone(self.refusal({RATE: case}, ran))  # on disk, but not in the approved project

    def test_an_approved_change_inside_a_test_needs_that_test_to_run(self):
        text = ("import unittest\n\ndef helper():\n    return 1\n\nclass Rate(unittest.TestCase):\n"
                "    def test_first(self):\n        self.assertEqual(helper(), 1)\n        self.assertTrue(1)\n\n"
                "    def test_last(self):\n\n        self.assertEqual(helper(), 2)")
        manifest = {**self.existing(RATE, text), **self.existing(TAX, text)}
        first, last = ("", RATE, "Rate.test_first"), ("", RATE, "Rate.test_last")

        def answer(lines, *ran):
            # The method ran on the original too: a changed test is no new test.
            return self.refusal({}, *ran, before=ran, manifest=manifest, updates=[{"path": RATE, "before": lines}])

        for lines, ran, other, name in (
                ("        self.assertEqual(helper(), 1)", first, last, "test_first"),
                ("        self.assertTrue(1)\n", first, last, "test_first"),
                ("        self.assertEqual(helper(), 1)\n        self.assertTrue(1)", first, last, "test_first"),
                ("        self.assertEqual(helper(), 2)", last, first, "test_last"),
                ("\n        self.assertEqual(helper(), 2)", last, first, "test_last")):
            with self.subTest(lines=lines):
                self.assertIsNone(answer(lines, ran))
                self.assertEqual(answer(lines, other),
                                 f"MISSING_EVIDENCE: GREEN did not run the updated test in {RATE}: Rate.{name}")
        # A helper, a declaration, lines of two tests, part of a line and a line that is gone belong to no single test.
        for lines in ("    return 1", "    def test_first(self):",
                      "        self.assertTrue(1)\n\n    def test_last(self):",
                      "self.assertTrue(1)", "        self.assertEqual(helper(), 3)"):
            with self.subTest(lines=lines):
                self.assertIsNone(answer(lines, ("", RATE, "Rate.test_other")))
        # The same line in another file of the change belongs to another test.
        self.assertIsNone(self.refusal({TAX: text}, first, before=[first], manifest=manifest,
                                       updates=[{"path": RATE, "before": "        self.assertTrue(1)"}]))
        # Without the class in the report there is no method to hold the change to.
        self.assertIsNone(answer("        self.assertTrue(1)", ("", "tests.test_rate", "test_last")))

    def test_a_saved_proof_that_does_not_tell_what_ran_needs_a_new_build(self):
        rerun = "MISSING_EVIDENCE: saved GREEN checkpoint lacks Python per-file test proof. Rerun GREEN."
        self.proof.parent.mkdir()
        for name, saved, answer in (
                ("missing", None, rerun), ("cut", b'{"version": 1', rerun), ("not text", b"\xff\xfe\xfd", rerun),
                ("another shape", b"[]", rerun),
                ("another version", json.dumps({**SAVED, "version": 2}).encode(), rerun),
                ("without its lists", b'{"version": 1}', NOT_CONFIRMED.format(RATE, "Rate.test_new"))):
            if saved is not None:
                self.proof.write_bytes(saved)
            with self.subTest(name=name):
                with self.assertRaises(Blocked) as caught:
                    python_methods.verify_python_proof(self.root, self.root, {}, {RATE: CASE})
                self.assertEqual(str(caught.exception), answer)
                # A task without Python tests has nothing to prove.
                python_methods.verify_python_proof(self.root, self.root, {}, {"src/Rate.kt": "class Rate"},
                                                   [{"path": "tests/rate.txt", "before": "x"}])
        self.proof.unlink()
        with self.assertRaisesRegex(Blocked, "Rerun GREEN"):
            python_methods.verify_python_proof(self.root, self.root, {}, {}, [{"path": RATE, "before": "x"}])

    def test_a_refused_build_saves_no_proof_and_a_test_that_ran_zero_times_did_not_run(self):
        for owner, name in ((RATE, "Rate.test_new"), ("tests.test_rate.Rate", "test_new")):
            with self.subTest(owner=owner), self.assertRaisesRegex(Blocked, "Rate.test_new"):
                python_methods.check_python_methods(self.root, {}, {RATE: CASE}, {},
                                                    {"CHECK-tests": {MethodId("", owner, name): 0}}, evidence=self.root)
            self.assertFalse(self.proof.exists())

    def test_new_test_files_are_those_the_runners_look_for_and_the_original_did_not_have(self):
        edits = dict.fromkeys(("tests/test_new.py", "tests/new_test.py", "tests/test_gone.py", "tests/test_old.py",
                               "tests/support.py", "tests/test_new.txt", "tests_new/latest.py"), "")
        manifest = {"tests/test_old.py": {"kind": "F"}, "tests/test_gone.py": {"kind": "M"}}
        self.assertEqual(list(python_methods.new_python_tests(manifest, edits)),
                         ["tests/test_new.py", "tests/new_test.py", "tests/test_gone.py"])


if __name__ == "__main__":
    unittest.main()
