"""Exercise GREEN against local synthetic reports without a build or provider."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, State, load_config, read_manifest
from verrun.evidence.inventory import MethodId
from verrun.feature_evidence import PYTHON_PROOF, check_python_methods, verify_python_proof
from verrun.quality import Quality, needs_new_test_method, new_test_methods
from verrun.workflow import Workflow


TEST = "tests/test_rate.py"
SOURCE = "src/rate.py"
OLD = "class Rate:\n    def test_old(self):\n        assert 1\n"
ADDED = "    def test_new(self):\n        assert 2\n"
UPDATE = dict(path=TEST, before="        assert 1", after="        assert 3", reason="The rule changed")


class GreenMethodProofTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for path, text in [(TEST, OLD), (SOURCE, "value = 1\n")]:
            (root / path).parent.mkdir(parents=True)
            (root / path).write_text(text)
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        local = root / cfg["verrun"]["local_directory"]
        task = dict(id="F001", directory=".verrun/local/tasks/F001", kind="improvement",
                    implementation_files=[SOURCE], test_files=[TEST], verification="green", production_changed=True)
        self.flow = Workflow(root, cfg, task, State(local / task["id"], task), None, Quality(cfg))
        fingerprint, manifest = read_manifest(root, [TEST, SOURCE])
        base = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.flow.data.update(baseline=base, edits={TEST: OLD + ADDED, SOURCE: "value = 2\n"})
        self.flow.state.save()
        self.enterContext(patch("verrun.workflow.identity", return_value=base))
        self.enterContext(patch.object(Quality, "runtime_identity", return_value=[{"python3": ["stub", 1]}, {}]))
        self.enterContext(patch.object(Quality, "process", side_effect=AssertionError("unexpected command")))
        self.enterContext(patch.object(Quality, "green", autospec=True, side_effect=self.green))
        self.base_methods = [(TEST, "test_old")]
        self.extra = []
        self.passed = True

    def green(self, quality, task, workspace, evidence, before, edited, derived=None):
        methods = self.base_methods + (self.extra if edited else [])
        body = "".join(f'<testcase name="{name}" origin="{path}::Rate.{name}"/>' for path, name in methods)
        (workspace / "build").mkdir()
        (workspace / "build/tests.xml").write_text(
            f'<testsuite name="tests" tests="{len(methods)}" errors="0" failures="0">{body}</testsuite>')
        counts, _ = quality.collect(workspace, "build/tests.xml", evidence, "UNITTEST-tests")
        passed = self.passed or not edited
        return [dict(gate="UNITTEST", passed=passed, exit_code=0 if passed else 1, reports={"tests": counts}, **counts)]

    def check(self):
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        return self.flow.quality_run("green")[-1]["baseline_inventory"]

    def test_new_files_need_proof_including_explicit_missing_manifest_entries(self):
        task = self.flow.task
        for kind in ("feature", "improvement", "bug", "security", "refactor"):
            for manifest in ({}, {TEST: {"kind": "M"}}):
                with self.subTest(kind=kind, manifest=manifest):
                    self.assertTrue(needs_new_test_method(dict(task, kind=kind), manifest))
        for change in (dict(kind="docs"), dict(verification="preserve"), dict(verification="red"),
                       dict(test_files=[])):
            self.assertFalse(needs_new_test_method({**task, **change}, {}))

    def test_existing_file_additions_cannot_pass_with_only_the_old_inventory(self):
        for kind in ("feature", "improvement", "bug", "refactor", "security"):
            self.flow.task["kind"] = kind
            with self.subTest(kind=kind), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*new test method"):
                self.check()
            self.assertFalse(self.flow.data.get("quality_checkpoints"))

    def test_new_file_needs_a_report_from_its_own_origin(self):
        path = "tests/test_new.py"
        self.flow.task["test_files"] = [path]
        del self.flow.data["edits"][TEST]
        self.flow.data["edits"][path] = "class Rate:\n" + ADDED
        self.extra = [(TEST, "test_new")]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            self.check()
        self.extra = [(path, "test_new")]
        self.assertEqual(self.check()["new_test_methods"], 1)

    def test_one_new_native_file_cannot_supply_evidence_for_an_undiscovered_second_file(self):
        first, second = "tests/test_a.py", "tests/test_b.py"
        self.flow.task["test_files"] = [first, second]
        del self.flow.data["edits"][TEST]
        for path, name in ((first, "test_a"), (second, "test_b")):
            self.flow.data["edits"][path] = ("import unittest\nclass Rate(unittest.TestCase):\n"
                                             f"    def {name}(self): self.assertTrue(True)\n")
        self.extra = [(first, "test_a")]
        with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*test_b.py.*Rate.test_b"):
            self.check()
        self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.extra.append((second, "test_b"))
        self.assertEqual(self.check()["new_test_methods"], 2)

    def test_an_unreported_second_class_is_recognised_with_simple_import_aliases(self):
        for statement, base in (("import unittest as ut", "ut.TestCase"),
                                ("from unittest import TestCase", "TestCase"),
                                ("from unittest import TestCase as Case", "Case")):
            self.flow.data["edits"][TEST] = OLD + ADDED + f"{statement}\nclass Missing({base}):\n" + ADDED
            self.extra = [(TEST, "test_new")]
            with self.subTest(statement=statement), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*Missing.test_new"):
                self.check()

    def test_no_source_origin_means_no_inferred_class_identity(self):
        edits = {TEST: "import unittest\nclass Missing(unittest.TestCase):\n" + ADDED}
        candidate = {"group": {MethodId("", "tests.test_rate", "test_new"): 1}}
        check_python_methods(self.flow.root, {}, edits, {}, candidate)

    def test_an_unrelated_class_with_the_same_base_name_is_not_inferred(self):
        self.flow.data["edits"][TEST] += "from app import TestCase\nclass Mixin(TestCase):\n" + ADDED
        self.extra = [(TEST, "test_new")]
        self.assertEqual(self.check()["new_test_methods"], 1)

    def test_an_existing_file_cannot_cover_the_same_method_added_in_a_second_file(self):
        path = "tests/test_tax.py"
        self.flow.task["test_files"].append(path)
        (self.flow.root / path).write_text(OLD)
        fingerprint, manifest = read_manifest(self.flow.root, [TEST, SOURCE, path])
        self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
        self.flow.data["edits"][path] = OLD + ADDED
        self.base_methods.append((path, "test_old"))
        self.extra = [(TEST, "test_new")]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*test_tax.py"):
            self.check()
        self.extra.append((path, "test_new"))
        self.assertEqual(self.check()["new_test_methods"], 2)

    def test_an_extra_invocation_or_a_different_file_cannot_supply_the_method(self):
        for extra in ([(TEST, "test_old")], [("tests/unrelated.py", "test_new")]):
            self.extra = extra
            with self.subTest(extra=extra), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                self.check()

    def test_failed_gate_keeps_its_diagnosis_even_if_both_inventories_are_available(self):
        self.passed = False
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        with patch("verrun.workflow_verification.parallel_green",
                   side_effect=lambda candidate, quality, baseline, original: (candidate(), baseline())):
            result = self.flow.quality_run("green")[-1]
        self.assertFalse(result["passed"])
        self.assertEqual(result["exit_code"], 1)
        self.assertNotIn("new_test_methods", result["baseline_inventory"])
        self.assertFalse(self.flow.data.get("quality_checkpoints"))

    def test_same_method_with_two_subtests_counts_once_and_replay_requires_evidence(self):
        self.extra = [(TEST, "test_new")] * 2
        self.assertEqual(self.check()["new_test_methods"], 1)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        checkpoint["records"][-1]["baseline_inventory"].pop("new_test_methods")
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            self.check()

    def test_one_visible_addition_cannot_hide_another_in_the_same_reported_class(self):
        self.flow.data["edits"][TEST] += ADDED.replace("test_new", "test_hidden")
        self.extra = [(TEST, "test_new")]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*test_hidden"):
            self.check()
        self.extra.append((TEST, "test_hidden"))
        self.assertEqual(self.check()["new_test_methods"], 2)

    def test_an_unreported_helper_class_is_not_assumed_to_be_a_test_owner(self):
        self.flow.data["edits"][TEST] += "class Mixin:\n    def test_inherited(self): pass\n"
        self.extra = [(TEST, "test_new")]
        self.assertEqual(self.check()["new_test_methods"], 1)

    def test_dotted_report_owners_without_an_origin_must_match_the_python_file(self):
        task = dict(self.flow.task, red_selector_kind="file_path")
        candidate = {"group": {MethodId("", "tests.test_rate.Rate", "test_new"): 1,
                               MethodId("", "tests.test_wrong.Rate", "test_extra"): 1}}
        self.assertEqual(new_test_methods(task, {}, candidate), 1)

    def test_approved_assertion_needs_its_own_existing_test_to_run(self):
        source = "import unittest\nclass Rate(unittest.TestCase):\n    def test_old(self):\n        assert 1\n"
        (self.flow.root / TEST).write_text(source)
        fingerprint, manifest = read_manifest(self.flow.root, [TEST, SOURCE])
        self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
        del self.flow.data["edits"][TEST]
        self.flow.data["refinement"] = {"test_updates": [UPDATE]}
        self.flow.use_test_updates()
        self.base_methods = [("tests/test_elsewhere.py", "test_old")]
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*Rate.test_old"):
            self.check()
        self.extra = [(TEST, "test_old")]
        self.assertNotIn("new_test_methods", self.check())

    def test_approved_replacement_alone_does_not_require_an_extra_method(self):
        del self.flow.data["edits"][TEST]
        self.flow.data["refinement"] = {"test_updates": [UPDATE]}
        self.flow.use_test_updates()
        self.assertNotIn("new_test_methods", self.check())

    def test_check_without_reports_accepts_only_approved_replacement_and_replays_it(self):
        self.flow.cfg["quality"]["checks"][0].pop("reports")
        del self.flow.data["edits"][TEST]
        self.flow.data["refinement"] = {"test_updates": [UPDATE]}
        self.flow.use_test_updates()
        self.flow.data["policy_hash"] = self.flow.policy_hash()
        def reportless(task, workspace, evidence, *args, **kwargs):
            (evidence / "check.log").write_text("check passed")
            return [dict(gate="UNITTEST", passed=True, exit_code=0)]

        with patch.object(Quality, "green", side_effect=reportless) as run:
            for _ in range(2):
                self.assertTrue(self.flow.quality_run("green")[-1]["passed"])
            run.assert_called_once()
            self.flow.data["before_updates"][TEST] = OLD + ADDED
            self.flow.data["edits"][TEST] += ADDED
            with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                self.flow.quality_run("green")

    def test_an_approved_replacement_does_not_hide_a_writer_addition_in_the_same_file(self):
        self.flow.data["refinement"] = {"test_updates": [UPDATE]}
        self.flow.use_test_updates()
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            self.check()

    def test_indirect_inheritance_same_file_and_imported_helper_require_second_file_proof(self):
        first, second = "tests/test_a.py", "tests/test_b.py"
        helper = "tests/helpers.py"
        helper_src = "import unittest\nclass BaseCase(unittest.TestCase):\n    pass\n"
        (self.flow.root / helper).write_text(helper_src)
        fingerprint, manifest = read_manifest(self.flow.root, [TEST, SOURCE, helper])
        self.flow.data["baseline"].update(fingerprint=fingerprint, manifest=manifest)
        self.flow.task["test_files"] = [first, second, helper]
        del self.flow.data["edits"][TEST]
        a_src = "import unittest\nclass Rate(unittest.TestCase):\n    def test_a(self): self.assertTrue(True)\n"
        cases = (
            ("same_file", "import unittest\nclass LocalBase(unittest.TestCase): pass\n"
                          "class Rate(LocalBase):\n    def test_b(self): assert False\n", "Rate.test_b"),
            ("imported_helper", "from tests.helpers import BaseCase\n"
                                "class Rate(BaseCase):\n    def test_b(self): assert False\n", "Rate.test_b"),
            ("standalone_func", "def test_b():\n    assert False\n", "test_b"),
        )
        for label, b_src, b_origin in cases:
            with self.subTest(case=label):
                self.flow.data["quality_checkpoints"] = {}
                self.flow.data["gates"] = []
                self.flow.data["edits"] = {SOURCE: "value = 2\n", first: a_src, second: b_src}
                self.extra = [(first, "test_a")]
                with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*test_b\.py"):
                    self.check()
                self.assertFalse(self.flow.data.get("quality_checkpoints"))
                # Pure helper file without tests stays allowed when both test files report real origins.
                if b_origin == "test_b":
                    def green_with_func(task, workspace, evidence, before, edited, derived=None):
                        items = [(p, f"Rate.{n}") for p, n in self.base_methods]
                        if edited:
                            items += [(first, "Rate.test_a"), (second, "test_b")]
                        body = "".join(f'<testcase name="{o}" origin="{p}::{o}"/>' for p, o in items)
                        (workspace / "build").mkdir(exist_ok=True)
                        (workspace / "build/tests.xml").write_text(
                            f'<testsuite name="tests" tests="{len(items)}" errors="0" failures="0">{body}</testsuite>')
                        counts, _ = self.flow.quality.collect(workspace, "build/tests.xml", evidence, "UNITTEST-tests")
                        return [dict(gate="UNITTEST", passed=True, exit_code=0, reports={"tests": counts}, **counts)]
                    with patch.object(Quality, "green", side_effect=green_with_func):
                        self.assertEqual(self.check()["new_test_methods"], 2)
                else:
                    self.extra = [(first, "test_a"), (second, "test_b")]
                    self.assertEqual(self.check()["new_test_methods"], 2)

    def test_dotted_report_without_origin_cannot_mask_missing_second_file(self):
        first, second = "tests/test_a.py", "tests/test_b.py"
        self.flow.task["test_files"] = [first, second]
        self.flow.data["edits"] = {
            SOURCE: "value = 2\n",
            first: "import unittest\nclass Good(unittest.TestCase):\n    def test_a(self): pass\n",
            second: "def test_b():\n    assert False\n",
        }
        candidate = {"UNITTEST-tests": {MethodId("", "tests.test_a.Good", "test_a"): 1}}
        with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*test_b\.py"):
            check_python_methods(self.flow.root, {}, self.flow.data["edits"], {}, candidate)
        candidate["UNITTEST-tests"][MethodId("", "tests.test_b", "test_b")] = 1
        check_python_methods(self.flow.root, {}, self.flow.data["edits"], {}, candidate)

    def test_dotted_pytest_report_needs_each_method_on_the_right_class_even_on_replay(self):
        original = {TEST: "class TestRate:\n" + ADDED}
        edits = {TEST: original[TEST] + ADDED.replace("test_new", "test_hidden")}
        cases = {MethodId("", "tests.test_rate.TestRate", "test_new"): 1}
        evidence = self.flow.state.directory
        for wrong_owner in (None, "tests.test_rate", "tests.test_rate.TestOther", "tests.test_other.TestRate"):
            with self.subTest(wrong_owner=wrong_owner):
                candidate = {"tests": cases.copy()}
                if wrong_owner:
                    candidate["tests"][MethodId("", wrong_owner, "test_hidden")] = 1
                with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*TestRate\.test_hidden"):
                    check_python_methods(self.flow.root, {}, edits, {}, candidate)
                check_python_methods(self.flow.root, {}, original, {}, candidate, evidence=evidence)
                with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*TestRate\.test_hidden"):
                    verify_python_proof(evidence, self.flow.root, {}, edits)
        cases[MethodId("", "tests.test_rate.TestRate", "test_hidden")] = 1
        check_python_methods(self.flow.root, {}, edits, {}, {"tests": cases}, evidence=evidence)
        verify_python_proof(evidence, self.flow.root, {}, edits)

    def test_dotted_report_from_a_different_module_cannot_satisfy_the_same_file(self):
        edits = {"payments/" + TEST: "class TestRate:\n" + ADDED}
        cases = {MethodId("orders", "tests.test_rate.TestRate", "test_new"): 1}
        with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*payments/tests/test_rate\.py"):
            check_python_methods(self.flow.root, {}, edits, {}, {"tests": cases})
        cases[MethodId("payments", "tests.test_rate.TestRate", "test_new")] = 1
        check_python_methods(self.flow.root, {}, edits, {}, {"tests": cases})

    def test_one_unqualified_method_cannot_cover_two_classes_in_the_same_file(self):
        edits = {TEST: "class TestRate:\n" + ADDED + "class TestTax:\n" + ADDED}
        for owner in ("tests.test_rate", "test_rate"):
            candidate = {"tests": {MethodId("", owner, "test_new"): 1}}
            with self.subTest(owner=owner), self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*TestTax"):
                check_python_methods(self.flow.root, {}, edits, {}, candidate)

    def test_replay_rejects_missing_or_altered_python_proof_in_manifest(self):
        self.extra = [(TEST, "test_new")]
        self.assertEqual(self.check()["new_test_methods"], 1)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        evidence = self.flow.state.directory / checkpoint["records"][0]["evidence"]
        changed = {TEST: "class Rate:\n" + ADDED.replace("test_new", "test_changed")}
        candidate = {"group": {MethodId("", TEST, "Rate.test_changed"): 1}}
        check_python_methods(self.flow.root, {}, changed, {}, candidate, evidence=evidence)
        with self.assertRaisesRegex(Blocked, "Cached verification evidence differs"):
            self.check()
        (evidence / PYTHON_PROOF).unlink()
        with self.assertRaisesRegex(Blocked, "Verification evidence manifest is incomplete"):
            self.check()

    def test_python_replay_and_legacy_checkpoint_refresh_enforce_per_file_proof(self):
        first, second = "tests/test_a.py", "tests/test_b.py"
        self.flow.task["test_files"] = [first, second]
        self.flow.data["edits"] = {
            SOURCE: "value = 2\n",
            first: "import unittest\nclass Rate(unittest.TestCase):\n    def test_a(self): pass\n",
            second: "import unittest\nclass Rate(unittest.TestCase):\n    def test_b(self): pass\n",
        }
        self.extra = [(first, "test_a"), (second, "test_b")]
        self.assertEqual(self.check()["new_test_methods"], 2)
        # Replaying a valid checkpoint reuses it without rebuilding.
        self.assertEqual(self.check()["new_test_methods"], 2)
        # Removing python proof file turns a saved checkpoint into a legacy checkpoint that must refresh/reject.
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        ev_dir = self.flow.state.directory / checkpoint["records"][0]["evidence"]
        py_proof = ev_dir / "baseline-inventory/python-methods.json"
        self.assertTrue(py_proof.is_file())
        py_proof.unlink()
        checkpoint["evidence"].pop(py_proof.relative_to(self.flow.state.directory).as_posix())
        self.extra = [(first, "test_a")]
        with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*test_b\.py"):
            self.check()


if __name__ == "__main__":
    unittest.main()
