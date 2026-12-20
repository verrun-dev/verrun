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


def permit(root, cfg=CFG, **changes):
    values = dict(root=root, task_id="F001", setup_digest=setup_digest(cfg), run_id="run-1")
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
        self.assertTrue(given.validate(setup=setup_digest(CFG), operation="check", root=self.root, task_id="F001"))
        for kwargs, words in (({"setup": "other"}, "build setup changed"), ({"operation": "red"}, "does not cover red"),
                              ({"root": self.root / "other"}, "another repository"),
                              ({"task_id": "F002"}, "another task"), ({"mode": "isolated"}, "local execution")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Blocked, words, msg=f"{MARK} {kwargs}"):
                given.validate(**kwargs)

    def test_invalid_permits_are_refused(self):
        for changes in ({"setup_digest": ""}, {"run_id": ""}, {"execution_mode": "remote"},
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

    def test_required_permit_refuses_before_any_process(self):
        quality = Quality(CFG, require_permit=True)
        with patch("verrun.quality.run_process") as run:
            with self.assertRaisesRegex(Blocked, "permission for this command"):
                quality.process(["python3", "-V"], self.root, self.root, "CHECK")
            run.assert_not_called()

    def test_a_permit_replaces_the_attended_flag_and_needs_no_terminal(self):
        quality = Quality(CFG, permit=permit(self.root))
        quality.attended = False  # a lost terminal in the middle of an approved run changes nothing
        with patch("verrun.quality.run_process", side_effect=finished) as run:
            quality.process(["python3", "-V"], self.root, self.root, "CHECK")
        self.assertEqual(run.call_count, 1, f"{MARK} the permit covers the check")

    def test_a_permit_for_another_setup_or_operation_is_refused(self):
        changed = {**CFG, "quality": {**CFG["quality"], "build_directories": ["target"]}}
        for quality, name, red in ((Quality(changed, permit=permit(self.root)), "CHECK", False),
                                   (Quality(CFG, permit=permit(self.root, allowed_operations={"check"})), "X-RED", True),
                                   (Quality(CFG, permit=permit(self.root, allowed_operations={"check"})), "GEN", False),
                                   (Quality(CFG, permit=permit(self.root, allowed_operations={"check"})), "DIFF-1", False),
                                   (Quality(CFG, permit=permit(self.root, allowed_operations={"check"})),
                                    "CHECK-BASELINE", False)):
            with self.subTest(name=name), patch("verrun.quality.run_process") as run:
                with self.assertRaises(Blocked, msg=f"{MARK} {name}"):
                    quality.process(["python3", "-V"], self.root, self.root, name, red=red)
                run.assert_not_called()

    def test_subrun_inherits_permit_and_executor_but_not_results(self):
        execution = LocalExecution(self.root / "scratch")
        given = permit(self.root)
        quality = Quality(CFG, cache=self.root / "cache", permit=given, execution=execution)
        quality.inventories["tests"] = {"x": 1}
        quality.attended = False
        other = quality.subrun()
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

        quality = Quality(CFG, execution=Remote())
        self.assertEqual(quality.runtime_identity(self.root), ["inside", str(self.root)], f"{MARK} delegated")
        with patch("verrun.quality.run_process") as run, self.assertRaisesRegex(Blocked, "local execution"):
            Quality(CFG, permit=permit(self.root), execution=Remote()).process(["x"], self.root, self.root, "CHECK")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
