"""Enforcement modules must affect policy_hash while presentation and statistics remain outside."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import rules
from verrun.core import State, load_config
from verrun.workflow import Workflow

SRC = Path(__file__).resolve().parents[1] / "src/verrun"
FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"

ENFORCEMENT = (
    "quality.py",
    "policy/strictness.py",
    "policy/write_access.py",
    "policy/approval_points.py",
    "policy/diff_summary.py",
    "policy/owner_stops.py",
    "feature_evidence.py",
    "verification/python_methods.py",
    "green_requirements.py",
    "migration_evidence.py",
    "baseline_cache.py",
    "class_evidence.py",
    "checkpoints.py",
    "state_reset.py",
)

NON_ENFORCEMENT = (
    "ui.py",
    "views.py",
    "metrics.py",
    "diagnostics.py",
    "live_status.py",
    "initialize.py",
    "onboarding.py",
    "workflow.py",
    "main.py",
)


class GuardedPolicyBoundaryTest(unittest.TestCase):
    def policy_hashes(self, src_dir):
        result = {}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
            cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
            for pipe in ("fast", "standard"):
                task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "kind": "feature",
                        "implementation_files": ["src/calc.py"], "test_files": ["tests/test_calc.py"],
                        "verification": "green", "pipeline": pipe}
                state = State(root / ".verrun/local/F001", task)
                state.data["pipeline"] = pipe
                flow = Workflow(root, cfg, task, state, None, None)
                with patch.object(rules, "CONTROLLER", src_dir):
                    result[pipe] = flow.policy_hash()
        return result

    def test_guarded_closure_excludes_presentation_and_orchestration(self):
        guarded = rules.guarded_sources()
        for name in ENFORCEMENT:
            self.assertIn(name, guarded, name)
        for name in NON_ENFORCEMENT:
            self.assertNotIn(name, guarded, name)
        # Guarded set stays a focused enforcement layer, not the whole engine.
        all_py = len(list(SRC.rglob("*.py")))
        self.assertLess(len(guarded), all_py)

    def test_single_file_mutation_changes_hash_only_for_enforcement_modules(self):
        with tempfile.TemporaryDirectory() as folder:
            copy_src = Path(folder) / "verrun"
            shutil.copytree(SRC, copy_src)
            baseline = self.policy_hashes(copy_src)
            for name in ENFORCEMENT:
                target = copy_src / name
                original = target.read_bytes()
                target.write_bytes(original + b"\n# enforcement probe\n")
                mutated = self.policy_hashes(copy_src)
                target.write_bytes(original)
                with self.subTest(enforcement=name):
                    self.assertNotEqual(mutated["fast"], baseline["fast"])
                    self.assertNotEqual(mutated["standard"], baseline["standard"])
            for name in NON_ENFORCEMENT:
                target = copy_src / name
                original = target.read_bytes()
                target.write_bytes(original + b"\n# presentation probe\n")
                mutated = self.policy_hashes(copy_src)
                target.write_bytes(original)
                with self.subTest(non_enforcement=name):
                    self.assertEqual(mutated["fast"], baseline["fast"])
                    self.assertEqual(mutated["standard"], baseline["standard"])


if __name__ == "__main__":
    unittest.main()
