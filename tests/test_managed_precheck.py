"""A failed private build is visible from the original checkout, even before refinement."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_check_before_first_call as checks
import test_managed_feature as managed
from verrun import main, precheck
from verrun.core import Blocked
from verrun.features import receipts, runner


class ManagedPrecheck(managed.Fixture):
    def setUp(self):
        super().setUp()
        self.local = self.root / ".verrun/local"
        self.lines = []
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(runner, "uuid4", return_value=SimpleNamespace(hex=self.key[8:])))
        self.args = SimpleNamespace(acceptance=None, kind="feature")
        self.plan = {"version": 1, "requirements": ["R1"], "parts": [
            {"id": "F001", "title": "Case list", "requirements": ["R1"], "dependencies": [],
             "requires_source": [], "implementation_files": ["src/new.py"], "test_files": ["tests/test_new.py"]}]}
        self.failure = checks.found(False, checks.EMPTY)
        self.failure["checks"][0]["integration_status"] = "ENVIRONMENT_FAILURE"
        self.run = self.enterContext(patch.object(precheck.check, "run", return_value=self.failure))
        self.enterContext(patch.object(precheck, "setup_problems", return_value=[]))
        self.task = {"id": "F001", "kind": "feature"}
        self.options = {"quality": {"checks": [{}], "java_versions": [21]}}

    def launch(self, command):
        return runner.run(self.root, self.cfg, self.args, "feature", self.plan,
                          command=command, ask=lambda _: "yes")

    def host(self, target):
        with patch.object(precheck.readiness, "read", return_value=("none", "")):
            return precheck.gate(target, self.options, target / ".verrun/local", None,
                                 self.task, "F001", self.lines.append)

    def test_isolated_failure_reaches_status_and_report_and_does_not_persist_on_next_attempt(self):
        def isolated(argv, target, **kwargs):
            quality = SimpleNamespace(execution=SimpleNamespace(java_checked=False, cache=None), runtimes=Mock())
            flow = SimpleNamespace(root=target, task=self.task, cfg=self.options, quality=quality)
            self.assertFalse(precheck.isolated_start(flow, target / ".verrun/local", self.lines.append))
            self.assertFalse(quality.execution.java_checked)
            return 2

        self.assertEqual(self.launch(isolated), 2)
        self.run.assert_called_once()
        self.assertIn("inside the sandbox", self.lines[-1])
        self.assertNotIn("tool directory", self.lines[-1])
        item = receipts.read(self.local, self.key)
        self.assertEqual(item["precheck_stop"], {"part": "F001", "reason": "isolated_docker"})
        self.assertEqual(item["parts"][0]["stage"], "BACKLOG")
        for verb in ("status", "report"):
            with redirect_stdout(StringIO()) as result:
                self.assertEqual(main.main([verb, self.key], self.root), 0)
            self.assertIn("inside the sandbox", result.getvalue())
            self.assertIn("feature --resume verrun/case-list", result.getvalue())
        self.args, self.plan = SimpleNamespace(resume=self.key), None
        self.assertEqual(self.launch(lambda *a, **kw: 2), 2)
        self.assertNotIn("precheck_stop", receipts.read(self.local, self.key))

    def test_host_docker_error_precedes_a_missing_report_even_for_a_standalone_task(self):
        self.assertFalse(self.host(self.root))
        self.assertIn("Check that Docker", self.lines[-1])
        self.assertNotIn("--review-checks", self.lines[-1])
        self.assertNotIn("--no-check", self.lines[-1])

    def test_private_host_build_does_not_offer_an_unrelated_local_task(self):
        self.failure["checks"][0].pop("integration_status")

        def dispatch(argv, target, **kwargs):
            self.assertFalse(self.host(target))
            return 2

        self.assertEqual(self.launch(dispatch), 2)
        self.assertNotIn("refine F001", self.lines[-1])
        self.assertNotIn("--no-check", self.lines[-1])
        item = receipts.read(self.local, self.key)
        self.assertEqual(item["precheck_stop"]["reason"], "source")
        item["precheck_stop"]["reason"] = "unexpected CLI text"
        receipts.save(self.local, item)
        with self.assertRaises(Blocked):
            receipts.read(self.local, self.key)


if __name__ == "__main__":
    unittest.main()
