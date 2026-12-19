"""Deterministic tests of the engine-owned checkpoint contract."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import checkpoints
from verrun.core import Blocked


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "green-evidence-synthetic"
        self.folder.mkdir()
        self.log = self.folder / "test.log"
        self.log.write_text("original")
        self.record = {"candidate": "candidate", "evidence": self.folder.name, "passed": True}
        self.saved = {"baseline_commit": "parent", "policy_hash": "policy",
                      "evidence": checkpoints.evidence_manifest(self.root, self.folder), "records": [self.record]}

    def check(self, **kwargs):
        return checkpoints.checked_records(self.root, self.saved, "parent", "policy",
                                           stage="green", candidate="candidate", complete=True, **kwargs)

    def test_every_input_binds_the_checkpoint_key(self):
        options = ["green", "parent", "candidate", {"checks": ["a"]}, "runtime", "policy"]
        original = checkpoints.key(*options, accepted=["red"], suite="suite")
        for index in range(len(options)):
            changed = list(options)
            changed[index] = "other"
            with self.subTest(index=index):
                self.assertNotEqual(original, checkpoints.key(*changed, accepted=["red"], suite="suite"))
        self.assertNotEqual(original, checkpoints.key(*options, accepted=["other"], suite="suite"))
        self.assertNotEqual(original, checkpoints.key(*options, accepted=["red"], suite="other"))
        self.assertEqual(original, checkpoints.key(*options, accepted=["red"], suite="suite"))

    def test_passing_green_cannot_hide_contradictory_counts(self):
        for field in ("errors", "failures", "skipped"):
            for value in (1, -1, False):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(Blocked, "contradicts"):
                    self.record[field] = value
                    self.check(passing=True)
                del self.record[field]

    def test_entire_manifest_is_checked(self):
        self.assertEqual([self.record], self.check(passing=True))
        self.log.write_text("changed")
        with self.assertRaisesRegex(Blocked, "evidence differs"):
            self.check()
        self.log.write_text("original")
        added = self.folder / "extra.log"
        added.write_text("unrecorded")
        with self.assertRaisesRegex(Blocked, "manifest is incomplete"):
            self.check()
        added.unlink()
        self.log.unlink()
        with self.assertRaisesRegex(Blocked, "manifest is incomplete"):
            self.check()

    def test_parent_policy_candidate_and_stage_are_checked(self):
        for name in ("baseline_commit", "policy_hash"):
            old = self.saved[name]
            self.saved[name] = "other"
            with self.subTest(name=name), self.assertRaises(Blocked):
                self.check()
            self.saved[name] = old
        self.record["candidate"] = "different"
        with self.assertRaisesRegex(Blocked, "Inconsistent"):
            self.check()
        self.record["candidate"] = "candidate"
        self.record["evidence"] = "red-evidence-synthetic"
        with self.assertRaisesRegex(Blocked, "Inconsistent"):
            self.check()

    def test_link_and_mixed_runs_are_rejected(self):
        link = self.folder / "linked.log"
        link.symlink_to(self.log)
        with self.assertRaisesRegex(Blocked, "Linked"):
            self.check()
        link.unlink()
        self.saved["records"].append({**self.record, "candidate": "different"})
        with self.assertRaisesRegex(Blocked, "Inconsistent"):
            self.check()

    def test_optional_missing_is_never_replayed_even_with_an_extra_flag(self):
        self.record.update(missing=True, reason="No optional runtime")
        self.saved["reusable"] = True
        self.assertFalse(checkpoints.reusable(self.saved, "green"))
        with self.assertRaisesRegex(Blocked, "passing"):
            self.check(passing=True)

    def test_preview_cannot_supply_a_passing_gate(self):
        self.record.update(passed=False, outcome="failed")
        self.assertTrue(checkpoints.reusable(self.saved, "preview"))
        for stage in ("green", "red", "unknown"):
            self.assertFalse(checkpoints.reusable(self.saved, stage))
        self.record["no_report"] = True
        self.assertFalse(checkpoints.reusable(self.saved, "preview"))

    def test_reject_linked_directory_and_outside_records(self):
        link = self.folder / "nested"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(Blocked, "Linked"):
            self.check()
        link.unlink()
        self.record["evidence"] = self.folder.name + "/../other"
        with self.assertRaisesRegex(Blocked, "Inconsistent"):
            self.check()

    def test_failed_tests_first_is_evidence_but_not_passing_proof(self):
        self.record["passed"] = False
        self.assertEqual([self.record], self.check())
        with self.assertRaisesRegex(Blocked, "passing"):
            self.check(passing=True)


if __name__ == "__main__":
    unittest.main()
