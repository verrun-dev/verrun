"""Suggestions and tasks share the same call protections without importing each other."""
from pathlib import Path
import subprocess
import sys
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))


class ModelCallBoundary(unittest.TestCase):
    def test_loading_suggestions_does_not_load_task_execution(self):
        # Import in a new process even if another test has loaded Workflow.
        code = """import sys
sys.path.insert(0, sys.argv[1])
import verrun.suggest
print(*sorted(set(sys.modules).intersection({'verrun.workflow', 'verrun.workflow_verification'})))
"""
        modules = subprocess.check_output([sys.executable, "-IB", "-c", code, str(SRC)], text=True)
        self.assertEqual(modules.strip(), "")

    def test_suggestion_and_task_use_the_same_call_and_journal(self):
        from verrun import model_call, suggest, workflow
        for name in ("recorded_call", "answer", "require_quota", "read_agents"):
            with self.subTest(name=name):
                self.assertIs(getattr(suggest, name), getattr(model_call, name))
                self.assertIs(getattr(workflow, name), getattr(model_call, name))
