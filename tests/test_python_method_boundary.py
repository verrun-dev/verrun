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

RATE = "tests/test_rate.py"
CASE = "import unittest\nclass Rate(unittest.TestCase):\n    def test_new(self): pass\n"
SIGNATURES = {
    "new_python_tests": "(manifest, edits)",
    "check_python_methods": "(root, manifest, edits, baseline, candidate, updates=(), *, evidence=None)",
    "record_python_proof": "(evidence, proof)",
    "verify_python_proof": "(evidence, root, manifest, edits, updates=())",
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


if __name__ == "__main__":
    unittest.main()
