"""Exercise GREEN with real snapshots, JUnit evidence and a fake build that only writes local fixtures."""
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import checkpoints
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.quality import Quality
from verrun.workflow import Workflow


SOURCE = "src/calc.py"
ORIGINAL = "value = 0\n"


class GreenOverlapTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "src").mkdir()
        (root / SOURCE).write_text(ORIGINAL)
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        local = root / cfg["verrun"]["local_directory"]
        self.cache = local / "cache/baseline"
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "verification": "green",
                "implementation_files": [SOURCE], "test_files": [], "production_changed": True}
        quality = Quality(cfg, cache=local / "cache/consumers")
        self.flow = Workflow(root, cfg, task, State(local / task["id"], task), None, quality)
        fingerprint, manifest = read_manifest(root, [SOURCE])
        self.base = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.flow.data.update(baseline=self.base, policy_hash=self.flow.policy_hash())
        self.flow.state.save()
        self.enterContext(patch("verrun.workflow.identity", return_value=self.base))
        runtime = [{"python3": [sys.executable, 1]}, {}]
        self.runtime = self.enterContext(patch.object(Quality, "runtime_identity", return_value=runtime))
        self.enterContext(patch.object(Quality, "process", side_effect=AssertionError("unexpected build")))
        self.enterContext(patch.object(Quality, "green", autospec=True, side_effect=self.green))
        self.calls = []
        self.sync = None
        self.methods = ["test_add[1]", "test_add[2]", "test_double"]

    def green(self, quality, task, workspace, evidence, before, edited, derived=None):
        source = (workspace / SOURCE).read_text()
        self.calls.append((source, workspace, evidence))
        self.assertEqual(source, edited.get(SOURCE, ORIGINAL))
        if self.sync:
            self.sync(quality, bool(edited), workspace)
        names = self.methods if edited else ["test_add[1]", "test_add[2]", "test_double"]
        body = "".join(f'<testcase classname="Calc" name="{name}"/>' for name in names)
        (workspace / "build").mkdir()
        (workspace / "build/tests.xml").write_text(
            f'<testsuite name="calc" tests="{len(names)}" errors="0" failures="0">{body}</testsuite>')
        (evidence / "UNITTEST.stdout.log").write_text(source)
        counts, _ = quality.collect(workspace, "build/tests.xml", evidence, "UNITTEST-tests")
        return [dict(gate="UNITTEST", passed=True, exit_code=0, reports={"tests": counts}, **counts)]

    def run_green(self, number):
        self.flow.data["edits"][SOURCE] = f"value = {number}\n"
        return self.flow.quality_run("green")[-1]

    def test_cold_checks_overlap_and_use_independent_snapshots_and_evidence(self):
        together = threading.Barrier(2, timeout=10)
        self.sync = lambda quality, edited, workspace: together.wait()
        record = self.run_green(1)
        self.assertCountEqual([source for source, _, _ in self.calls], [ORIGINAL, "value = 1\n"])
        self.assertEqual(len({workspace for _, workspace, _ in self.calls}), 2)
        self.assertEqual(len({evidence for _, _, evidence in self.calls}), 2)
        self.assertFalse(any(workspace.exists() for _, workspace, _ in self.calls))
        evidence = self.flow.state.directory / record["evidence"]
        self.assertEqual((evidence / "UNITTEST.stdout.log").read_text(), "value = 1\n")
        self.assertEqual((evidence / "baseline-inventory/UNITTEST.stdout.log").read_text(), ORIGINAL)

    def test_new_candidate_reuses_only_baseline_and_keeps_complete_independent_evidence(self):
        first = self.run_green(1)
        self.methods.remove("test_add[2]")
        second = self.run_green(2)
        self.assertCountEqual([source for source, _, _ in self.calls], [ORIGINAL, "value = 1\n", "value = 2\n"])
        reduction, = second["baseline_inventory"]["reduced"]
        self.assertEqual((reduction["identity"]["method"], reduction["baseline"], reduction["candidate"]),
                         ("test_add", 2, 1))
        self.assertNotEqual(first["evidence"], second["evidence"])
        old, new = (self.flow.state.directory / item["evidence"] / "baseline-inventory" for item in (first, second))
        files = checkpoints.evidence_manifest(old, old)
        self.assertIn("UNITTEST-tests/tests.xml", files)
        self.assertIn("UNITTEST-tests.digests.json", files)
        self.assertEqual(checkpoints.evidence_manifest(new, new), files)
        for name in files:
            self.assertEqual((new / name).stat().st_nlink, 1)
        shutil.rmtree(self.cache)
        shutil.rmtree(old)
        self.assertEqual(self.run_green(2), second, "the new checkpoint replays without either external source")
        self.assertEqual(len(self.calls), 3)

    def test_lost_methods_still_block_on_a_cache_hit(self):
        self.run_green(1)
        self.methods.remove("test_double")
        with self.assertRaisesRegex(Blocked, "lost methods.*test_double"):
            self.run_green(2)
        self.assertEqual(len(self.calls), 3)

    def feature_with_new_tests(self):
        name = "tests/test_rate.py"
        self.flow.task.update(kind="feature", test_files=[name])
        self.flow.data["edits"][name] = "def test_rate(): assert 1 + 1 == 2\n"
        self.flow.data["policy_hash"] = self.flow.policy_hash()

    def test_green_feature_cannot_reach_review_with_only_the_old_tests(self):
        self.feature_with_new_tests()
        self.flow.data["stage"] = "GREEN_VERIFICATION"
        self.flow.data["edits"][SOURCE] = "value = 3\n"
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*new test method"):
            self.flow.implement("GREEN_VERIFICATION")
        self.assertEqual(self.flow.data["stage"], "GREEN_VERIFICATION")
        self.assertNotIn("verified_candidate", self.flow.data)
        self.assertFalse(self.flow.data.get("quality_checkpoints"))

    def test_feature_needs_a_new_method_even_with_cached_baseline_and_an_extra_parameter(self):
        self.feature_with_new_tests()
        self.methods.append("test_rate")
        record = self.run_green(1)
        self.assertEqual(record["baseline_inventory"]["new_test_methods"], 1)
        self.assertEqual(self.run_green(1), record)
        self.methods[-1] = "test_add[3]"
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*new test method"):
            self.run_green(2)
        self.assertEqual(len(self.calls), 3)

    def test_feature_replay_without_discovery_evidence_cannot_pass(self):
        self.feature_with_new_tests()
        self.methods.append("test_rate")
        self.run_green(1)
        checkpoint, = self.flow.data["quality_checkpoints"].values()
        checkpoint["records"][-1]["baseline_inventory"].pop("new_test_methods")
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE.*new test method"):
            self.run_green(1)
        self.assertEqual(len(self.calls), 2)

    def test_damaged_cache_and_absent_runtime_rerun_the_clean_source(self):
        self.run_green(1)
        report, = self.cache.rglob("tests.xml")
        report.write_bytes(b"tampered")
        second = self.run_green(2)
        restored = self.flow.state.directory / second["evidence"] / "baseline-inventory/UNITTEST-tests/tests.xml"
        self.assertIn(b"test_double", restored.read_bytes())
        self.runtime.return_value = None
        self.run_green(3)
        self.run_green(4)
        self.run_green(4)
        self.assertEqual([source for source, _, _ in self.calls].count(ORIGINAL), 5)

    def assert_no_publication(self):
        self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.assertFalse(list(self.cache.rglob("tests.xml")))
        self.sync = None
        self.run_green(2)
        self.assertEqual([source for source, _, _ in self.calls].count(ORIGINAL), 2,
                         "the next candidate must run the baseline again")

    def check_source_change(self, candidate, reason):
        together = threading.Barrier(2, timeout=10)

        def tamper(quality, edited, workspace):
            together.wait()
            if edited == candidate:
                (workspace / SOURCE).write_text("changed by build\n")

        self.sync = tamper
        with self.assertRaisesRegex(Blocked, reason):
            self.run_green(1)
        self.assert_no_publication()

    def test_modified_baseline_sources_never_publish_an_inventory(self):
        self.check_source_change(False, "Baseline inventory check changed source files")

    def test_modified_candidate_sources_never_publish_an_inventory(self):
        self.check_source_change(True, "Quality command changed candidate files")

    def check_cancellation(self, candidate, failure):
        together = threading.Barrier(2, timeout=10)
        finished = threading.Event()

        def interrupt(quality, edited, workspace):
            quality.cancel = threading.Event()
            together.wait()
            if edited == candidate:
                raise failure
            if quality.cancel.wait(10):
                finished.set()
            raise Blocked("cancelled")

        self.sync = interrupt
        with self.assertRaisesRegex(type(failure), str(failure)):
            self.run_green(1)
        self.assertTrue(finished.is_set())
        self.assertFalse(any(workspace.exists() for _, workspace, _ in self.calls))
        self.assert_no_publication()

    def test_interruption_cancels_and_joins_the_baseline_worker(self):
        self.check_cancellation(True, KeyboardInterrupt("interrupted"))

    def test_baseline_error_cancels_and_joins_the_candidate_worker(self):
        self.check_cancellation(False, Blocked("baseline failed"))

    def test_failed_candidate_keeps_its_gate_diagnosis_when_baseline_also_fails(self):
        together = threading.Barrier(2, timeout=10)

        def failed(quality, task, workspace, evidence, before, edited, derived=None):
            together.wait()
            record = {"gate": "LINT", "passed": False, "exit_code": 1}
            if edited:
                record["baseline"] = {"passed": False, "build_said": ["unused name"]}
            return [record]

        with patch.object(Quality, "green", new=failed):
            self.assertEqual(self.run_green(1)["baseline"]["build_said"], ["unused name"])
        self.assertFalse(self.cache.exists())


if __name__ == "__main__":
    unittest.main()
