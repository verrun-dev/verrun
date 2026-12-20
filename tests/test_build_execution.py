"""BuildPermit and BuildExecution: the permission to run project commands and where they run."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_execution import BuildPermit, LocalExecution, OPERATIONS, setup_digest
from verrun.core import Blocked
from verrun.providers import ProcessResult
from verrun.quality import Quality

MARK = "[build permit]"
CFG = {"quality": {"build_directories": ["build"], "derived": [{"name": "GEN", "argv": ["gen"], "paths": ["gen/"]}]},
       "verrun": {"timeout_seconds": 10, "heartbeat_seconds": 1}}


def permit(repo, cfg=CFG, **changes):
    values = dict(root=repo, task_id="F001", setup_digest=setup_digest(cfg), run_id="run-1")
    values.update(changes)
    return BuildPermit(**values)


def finished(argv, cwd, **kwargs):
    return ProcessResult(argv, 0, 0.01, "", "")


class BuildPermitTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_permit_is_frozen_and_normalised(self):
        given = permit(self.root, allowed_operations={"red", "check"})
        self.assertEqual(given.root, self.root.resolve(), f"{MARK} the root is resolved")
        self.assertIsInstance(given.allowed_operations, frozenset, f"{MARK} operations are frozen")
        with self.assertRaises(Exception, msg=f"{MARK} a permit cannot be changed"):
            given.task_id = "F002"

    def test_permit_refuses_what_it_does_not_cover(self):
        given = permit(self.root, allowed_operations={"check"})
        inputs = dict(setup=setup_digest(CFG), operation="check", root=self.root, task_id="F001", mode="local")
        self.assertTrue(given.validate(**inputs))
        for kwargs, words in (({"setup": "other"}, "build setup changed"), ({"operation": "red"}, "does not cover red"),
                              ({"root": self.root / "other"}, "another repository"),
                              ({"task_id": "F002"}, "another task"), ({"mode": "isolated"}, "local execution")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Blocked, words, msg=f"{MARK} {kwargs}"):
                given.validate(**{**inputs, **kwargs})

    def test_validation_never_treats_missing_values_as_wildcards(self):
        given = permit(self.root)
        complete = dict(root=self.root, task_id="F001", operation="check", setup=setup_digest(CFG), mode="local")
        for key in complete:
            with self.subTest(field=key), self.assertRaises(Blocked):
                given.validate(**{**complete, key: None})

    def test_invalid_permits_are_refused(self):
        for changes in ({"root": None}, {"task_id": None}, {"task_id": ""}, {"setup_digest": ""}, {"run_id": ""}, {"execution_mode": "remote"},
                        {"allowed_operations": {"shell"}}, {"allowed_operations": set()}):
            with self.subTest(changes=changes), self.assertRaises(Blocked, msg=f"{MARK} {changes}"):
                permit(self.root, **changes)
        self.assertEqual(permit(self.root).allowed_operations, OPERATIONS, f"{MARK} all operations by default")


class QualityPermitTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_without_permit_the_attended_flag_still_decides(self):
        quality = Quality(CFG)
        with patch("verrun.quality.run_process", side_effect=finished) as run:
            quality.process(["python3", "-V"], self.root, self.root, "CHECK")
            quality.attended = False
            with self.assertRaisesRegex(Blocked, "Unattended candidate checks"):
                quality.process(["python3", "-V"], self.root, self.root, "CHECK")
        self.assertEqual(run.call_count, 1, f"{MARK} only the attended check started a process")

    def test_permission_alone_cannot_supply_the_callers_identity(self):
        with patch("verrun.quality.run_process", side_effect=finished) as run:
            with self.assertRaises(Blocked):
                Quality(CFG, permit=permit(self.root)).process(["test"], self.root, self.root, "CHECK")
            run.assert_not_called()

    def test_wrong_or_incomplete_identity_stops_processes_and_runtime_probes(self):
        execution = LocalExecution()
        given = permit(self.root)
        for root, task in ((None, "F001"), (self.root, None), (self.root / "other", "F001"), (self.root, "F002")):
            with self.subTest(root=root, task=task), patch.object(execution, "run") as run, \
                    patch.object(execution, "runtime_identity") as probe:
                quality = Quality(CFG, root=root, task_id=task, execution=execution, permit=given)
                for runner in (quality, quality.subrun()):
                    with self.assertRaises(Blocked):
                        runner.process(["test"], self.root, self.root, "CHECK")
                    with self.assertRaises(Blocked):
                        runner.runtime_identity(self.root)
                run.assert_not_called()
                probe.assert_not_called()

    def test_required_permit_refuses_before_any_process(self):
        quality = Quality(CFG, require_permit=True)
        with patch("verrun.quality.run_process") as run:
            with self.assertRaisesRegex(Blocked, "permission for this command"):
                quality.process(["python3", "-V"], self.root, self.root, "CHECK")
            run.assert_not_called()

    def test_a_permit_replaces_the_attended_flag_and_needs_no_terminal(self):
        quality = Quality(CFG, root=self.root, task_id="F001", permit=permit(self.root))
        quality.attended = False  # a lost terminal in the middle of an approved run changes nothing
        with patch("verrun.quality.run_process", side_effect=finished) as run:
            quality.process(["python3", "-V"], self.root, self.root, "CHECK")
        self.assertEqual(run.call_count, 1, f"{MARK} the permit covers the check")

    def test_a_permit_for_another_setup_or_operation_is_refused(self):
        changed = {**CFG, "quality": {**CFG["quality"], "build_directories": ["target"]}}
        given = permit(self.root, allowed_operations={"check"})
        for cfg, name, red in ((changed, "CHECK", False), (CFG, "X-RED", True), (CFG, "GEN", False),
                               (CFG, "DIFF-1", False), (CFG, "CHECK-BASELINE", False)):
            quality = Quality(cfg, root=self.root, task_id="F001", permit=given)
            with self.subTest(name=name), patch("verrun.quality.run_process") as run:
                with self.assertRaises(Blocked, msg=f"{MARK} {name}"):
                    quality.process(["python3", "-V"], self.root, self.root, name, red=red)
                run.assert_not_called()

    def test_subrun_inherits_permit_and_executor_but_not_results(self):
        execution = LocalExecution(self.root / "scratch")
        given = permit(self.root)
        quality = Quality(CFG, root=self.root, task_id="F001", cache=self.root / "cache", permit=given, execution=execution)
        quality.inventories["tests"] = {"x": 1}
        quality.attended = False
        other = quality.subrun()
        self.assertEqual((other.root, other.task_id), (self.root.resolve(), "F001"))
        self.assertIs(other.permit, given, f"{MARK} the same permit")
        self.assertIs(other.execution, execution, f"{MARK} the same executor")
        self.assertEqual(other.cache, quality.cache, f"{MARK} the same cache")
        self.assertFalse(other.attended, f"{MARK} the same attended state")
        self.assertEqual(other.inventories, {}, f"{MARK} nothing the first run collected")
        required = Quality(CFG, require_permit=True).subrun()
        self.assertTrue(required.require_permit, f"{MARK} a required permit stays required")

    def test_scratch_root_is_configurable(self):
        execution = LocalExecution(self.root / "scratch")
        quality = Quality(CFG, execution=execution)
        homes = []

        def run(argv, cwd, **kwargs):
            homes.append(Path(kwargs["env"]["HOME"]))
            return finished(argv, cwd)

        with patch("verrun.quality.run_process", side_effect=run):
            quality.process(["python3", "-V"], self.root, self.root, "CHECK")
        self.assertTrue(homes[0].is_relative_to(self.root / "scratch"), f"{MARK} home under the scratch root")
        self.assertFalse(homes[0].exists(), f"{MARK} the scratch folder is removed afterwards")

    def test_runtime_identity_goes_through_the_executor(self):
        class Remote(LocalExecution):
            mode = "isolated"

            def runtime_identity(self, quality, cwd):
                return ["inside", str(cwd)]

        quality = Quality(CFG, root=self.root, task_id="F001", execution=Remote())
        self.assertEqual(quality.runtime_identity(self.root), ["inside", str(self.root)], f"{MARK} delegated")
        with patch("verrun.quality.run_process") as run, self.assertRaisesRegex(Blocked, "local execution"):
            quality = Quality(CFG, root=self.root, task_id="F001", permit=permit(self.root), execution=Remote())
            quality.process(["x"], self.root, self.root, "CHECK")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
