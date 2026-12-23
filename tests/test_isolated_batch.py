"""Offline batch mode must be explicit, task-bound and stop for owner-only decisions."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main as app
from verrun.core import Blocked, State, load_config
from verrun.intake import register, load_tasks


class IsolatedBatchTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve() / 'project'
        shutil.copytree(Path(__file__).parent / 'fixtures/python-project', self.root)
        self.cfg = load_config(self.root / '.verrun/verrun.toml')
        self.key, _ = register(self.root, self.cfg, 'Calculate totals', 'bug', 'P1', [])
        load_tasks(self.root, self.cfg)
        self.task = self.cfg['tasks'][self.key]
        self.local = self.root / '.verrun/local'
        self.backend = self.enterContext(patch.object(app, 'IsolatedExecution'))
        self.executor = self.backend.return_value
        self.executor.mode = 'isolated'
        self.executor.isolated = True
        self.executor.cache = Path(scratch.name) / 'cache'
        self.enterContext(patch.object(app, 'terminal_answer', side_effect=AssertionError("unexpected input")))
        self.enterContext(redirect_stdout(StringIO()))

    def test_refuse_without_backend_and_preview_makes_no_sandbox(self):
        self.backend.available.return_value = False
        self.assertEqual(app.main(['run-all', '--isolated', '--dry-run'], self.root), 0)
        self.assertEqual(app.main(['run-all', '--isolated'], self.root), app.STOPPED)
        self.backend.assert_not_called()

    def test_explicit_batch_alone_grants_an_isolated_permit_and_always_cleans_up(self):
        original = app.main
        def resume(argv, root, *, carried):
            self.assertEqual(argv[:4], ['resume', self.key, '--auto', '--non-interactive'])
            self.assertIs(carried.executor, self.executor)
            state = State(self.local / self.key, self.task)
            args = SimpleNamespace(automatic_run=carried)
            flow = app.flow_for(root, self.cfg, self.task, state, args)
            self.assertIs(flow.quality.execution, self.executor)
            self.assertEqual(flow.quality.cache, self.executor.cache)
            self.assertTrue(carried.allow_builds(flow))
            flow.quality.check_permit('red')
            self.assertEqual(carried.permit.execution_mode, 'isolated')
            flow.task = dict(flow.task, id='F999')
            self.assertFalse(carried.allow_builds(flow))
            return app.STOPPED
        with patch.object(app, 'main', side_effect=resume) as nested:
            self.assertEqual(original(['run-all', '--isolated'], self.root), app.STOPPED)
            nested.assert_called_once()
        self.executor.cleanup.assert_called_once()

    def test_never_resume_a_pause_or_grant_an_ordinary_build(self):
        state = State(self.local / self.key, self.task)
        state.data['stage'] = 'PAUSED'
        state.directory.mkdir()
        state.save()
        self.assertEqual(app.main(['run-all', '--isolated'], self.root), app.STOPPED)
        self.backend.assert_not_called()
        auto = app.Auto('batch', executor=self.executor)
        flow = app.flow_for(self.root, self.cfg, self.task, state, SimpleNamespace())
        self.assertFalse(auto.allow_builds(flow))
        self.assertIsNone(auto.permit)

    def test_cancelled_work_is_closed_but_cannot_satisfy_a_dependency(self):
        state = State(self.local / self.key, self.task)
        state.directory.mkdir()
        state.move("CANCELLED", "No longer wanted")
        self.assertEqual(app.main(["run-all", "--isolated"], self.root), 0)
        register(self.root, self.cfg, "Count rows", "bug", "P1", [self.key])
        with self.assertRaisesRegex(Blocked, "unmet dependencies"):
            app.main(["run-all", "--isolated"], self.root)
        self.backend.assert_not_called()

    def test_dispatch_rechecks_a_pause_before_refinement_under_the_lock(self):
        state = State(self.local / self.key, self.task)
        state.directory.mkdir()
        state.move("PAUSED", "Owner requested a pause")
        auto = app.Auto("batch", executor=self.executor)
        with patch.object(app, "flow_for", side_effect=AssertionError("unexpected workflow")):
            self.assertEqual(app.main(["refine", self.key], self.root, carried=auto), app.STOPPED)

    def test_automatic_refinement_receives_the_requested_pipeline_and_retry(self):
        state = State(self.local / self.key, self.task)
        args = SimpleNamespace(subscription_only=True, authorize_claude=True, retry_agent=True, pipeline="fast")
        # The fixture is a folder without Git, which the delivery check rightly reports as unknown and stops on.
        # This test is about the flags that reach the refinement, so the check is answered here.
        ready = {"state": app.delivery.READY, "blockers": None, "reason": None, "commit": None, "fingerprint": None}
        with patch.object(app, "main", return_value=app.STOPPED) as nested, \
                patch.object(app.delivery, "readiness", return_value=ready):
            app.refine_first(self.root, self.cfg, self.task, state, args, [], "test", app.Auto("batch"))
        argv = nested.call_args.args[0]
        self.assertIn("--retry-agent", argv)
        self.assertEqual(argv[argv.index("--pipeline") + 1], "fast")
