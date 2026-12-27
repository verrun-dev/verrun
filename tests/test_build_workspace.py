"""Control builds must use their own source copy and prove exactly the accepted failures."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.kernel import Blocked
from verrun.verification.build_workspace import CandidateTree, negative_copy
from verrun.verification.run_evidence import negative_red_record


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = self.root / "candidate"
        self.work.mkdir()
        (self.work / "code").write_text("writer")
        self.tree = CandidateTree(self.work, {"code"}, ["build"])

    def test_generation_never_refreshes_unrelated_writer_files(self):
        (self.work / "code").write_text("overwritten")
        (self.work / "extra").write_text("generated")
        self.tree.include_generated({"extra"})
        with self.assertRaisesRegex(Blocked, "changed candidate"):
            self.tree.verify()

    def test_output_directory_does_not_exempt_new_source_or_changed_generated_files(self):
        (self.work / "build").mkdir()
        (self.work / "build" / "output").touch()
        self.tree.verify()
        (self.work / "extra").touch()
        with self.assertRaisesRegex(Blocked, "outside build"):
            self.tree.verify()
        self.tree.include_generated({"extra"})
        self.tree.verify()
        (self.work / "extra").write_text("changed")
        with self.assertRaisesRegex(Blocked, "changed candidate"):
            self.tree.verify()

    def test_negative_control_checks_the_baseline_copy_after_the_command_returns(self):
        def snapshot(folder, edits):
            folder.mkdir()
            (folder / "code").write_text("baseline")
            for path, text in edits.items():
                (folder / path).write_text(text)

        with self.assertRaisesRegex(Blocked, "Negative RED control changed source"):
            with negative_copy(self.root, self.root, {"code": {}}, {"test": "test edit"},
                               ["build"], snapshot) as (work, evidence):
                self.assertEqual(evidence, self.root / "negative-red")
                self.assertEqual((work / "test").read_text(), "test edit")
                self.assertEqual((work / "code").read_text(), "baseline")
                (work / "code").write_text("mutated")
        self.assertEqual((self.work / "code").read_text(), "writer")

    def test_same_test_count_is_insufficient_for_negative_red(self):
        accepted = [{"name": "a"}, {"name": "b"}]
        matching = [{"passed": True, "red_tests": list(reversed(accepted))}]
        self.assertEqual(negative_red_record(accepted, matching)["accepted"], 2)
        for records in ([], [{"passed": True, "red_tests": [{"name": "a"}, {"name": "c"}]}],
                        [{"passed": False, "red_tests": accepted}]):
            with self.subTest(records=records), self.assertRaisesRegex(Blocked, "Negative RED control failed"):
                negative_red_record(accepted, records)
        with self.assertRaisesRegex(Blocked, "ENVIRONMENT_FAILURE"):
            negative_red_record(accepted, [{"integration_status": "ENVIRONMENT_FAILURE"}])
