"""The IDE protocol can inspect task state and request a decision, never supply one by itself."""
from io import StringIO
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from verrun.controller import Controller, serve
from verrun.core import Blocked, State
from verrun import call_budget, main
from verrun.rules import Rules


class ControllerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.local = self.root / 'local'
        self.task = {'id': 'F001'}
        state = State(self.local / 'F001', self.task)
        state.data.update(stage='REFINED', events=[{'to': 'REFINED'}])
        state.directory.mkdir(parents=True)
        state.save()
        self.flow = Mock(task=self.task, data=state.data, state=state)
        self.flow.cfg = {"verrun": {}}
        self.flow.rules_changed = Rules.rules_changed
        self.calls = [{'stage': 'implement', 'model': 'writer'}, {'stage': 'final-review', 'model': 'reviewer'}]
        self.flow.scope_warning.return_value = None
        self.flow.planned_calls.return_value = self.calls
        self.flow.approval_value.return_value = {'scope': {}, 'policy_hash': 'a'}
        self.flow.approve.side_effect = lambda kind, cb: cb(kind, self.flow.approval_value(kind))
        self.confirm = Mock(return_value=True)
        self.client = Controller(self.root, Mock(return_value=self.flow), Mock(), self.confirm)
        self.client.project = Mock(return_value=({'tasks': {'F001': self.task}}, self.local))
        self.summary = self.enterContext(patch('verrun.views.approval_summary', return_value='Summary'))

    def test_click_requires_the_same_approval_and_host_confirmation(self):
        request = {'task': 'F001'}
        shown = self.client.call('approval', request)
        request.update(kind='baseline', digest=shown['digest'], decision='approve')
        self.assertTrue(self.client.call('approve', request)['approved'])
        self.confirm.assert_called_once_with('baseline', shown['binding'], 'Summary')
        self.confirm.return_value = False
        self.assertFalse(self.client.call('approve', request)['approved'])
        self.flow.approval_value.return_value = {'policy_hash': 'changed'}
        with self.assertRaisesRegex(Blocked, 'subject changed'):
            self.client.call('approve', request)
        self.assertEqual(self.confirm.call_count, 2)

    def test_scope_warning_is_present_in_preview_and_confirmation(self):
        self.flow.scope_warning.return_value = "Combined contract and migration"
        preview = self.client.call("approval", {"task": "F001"})
        self.assertIn("Combined contract and migration", preview["summary"])
        self.client.call("approve", {"task": "F001", "kind": "baseline",
                                     "digest": preview["digest"], "decision": "approve"})
        self.confirm.assert_called_once_with("baseline", preview["binding"], preview["summary"])

    def test_baseline_grants_only_the_previewed_calls_once(self):
        self.flow.approve.side_effect = lambda kind, cb: Rules.approve(self.flow, kind, cb)
        self.flow.grant.side_effect = lambda calls: call_budget.grant(self.flow, calls)
        request = {'task': 'F001'}
        shown = self.client.call('approval', request)
        self.assertEqual(shown['calls'], self.calls)
        self.assertEqual(self.summary.call_args.kwargs['calls'], self.calls)
        request.update(kind='baseline', digest=shown['digest'], decision='approve')
        self.confirm.return_value = False
        self.assertFalse(self.client.call('approve', request)['approved'])
        self.flow.grant.assert_not_called()
        self.confirm.return_value = True
        self.assertTrue(self.client.call('approve', request)['approved'])
        saved = State(self.local / 'F001', self.task).data
        self.assertIn('baseline', saved['approvals'])
        self.assertEqual(saved['model_calls'], {'planned': {'implement': 1, 'final-review': 1},
                                                'started': {}, 'extra': 0})
        with self.assertRaises(Blocked):
            self.client.call('approve', request)
        self.flow.grant.assert_called_once_with(self.calls)
        self.assertEqual(self.confirm.call_count, 2)

    def test_changed_model_invalidates_the_preview_even_when_the_scope_matches(self):
        request = {'task': 'F001'}
        shown = self.client.call('approval', request)
        self.flow.planned_calls.return_value = [dict(call, model='other') for call in self.calls]
        request.update(kind='baseline', digest=shown['digest'], decision='approve')
        with self.assertRaisesRegex(Blocked, 'subject changed'):
            self.client.call('approve', request)
        self.confirm.assert_not_called()
        self.flow.grant.assert_not_called()

    def test_plan_does_not_reset_the_model_budget(self):
        self.flow.data['stage'] = 'PLAN_APPROVAL_REQUIRED'
        request = {'task': 'F001'}
        shown = self.client.call('approval', request)
        request.update(kind='plan', digest=shown['digest'], decision='approve')
        self.assertTrue(self.client.call('approve', request)['approved'])
        self.flow.grant.assert_not_called()

    def test_no_callback_no_approval(self):
        self.client.confirm = None
        with self.assertRaises(Blocked):
            self.client.call('approve', {'task': 'F001', 'decision': 'approve'})
        self.flow.approve.assert_not_called()

    def test_stdio_is_json_only_and_events_can_be_polled(self):
        line = json.dumps({'jsonrpc':'2.0', 'method':'events', 'params':{'task':'F001'}, 'id':2})
        output = StringIO()
        serve(self.client, StringIO('oops\n' + line + '\n'), output)
        bad, ok = map(json.loads, output.getvalue().splitlines())
        self.assertIn('error', bad)
        self.assertEqual(ok['result']['events'], [{'to':'REFINED'}])
        self.assertEqual(self.client.call('events', {'task':'F001', 'cursor':1})['events'], [])
        self.assertTrue(main.build_parser().parse_args(['serve','--stdio']).stdio)

    def test_invalid_task_or_cursor_does_not_read_arbitrary_files(self):
        for request in [{'task':'../F001'}, {'task':'F001', 'cursor':-1}]:
            with self.assertRaises(Blocked):
                self.client.call('events', request)

    def test_diff_uses_engine_candidate(self):
        self.flow.diff_text.return_value = 'diff'
        self.flow.candidate_hash.return_value = 'hash'
        self.assertEqual(self.client.call('diff', {'task':'F001'}),
                         {'task':'F001', 'diff':'diff', 'candidate':'hash'})
        self.flow.prepare.assert_called_once_with(write=False)

    def test_git_error_is_one_reply_and_the_session_can_continue(self):
        ok = {"jsonrpc": "2.0", "method": "events", "params": {"task":"F001"}, "id": 3}
        rpc = [dict(ok, id=1, method="missing"), dict(ok, id=2), ok]
        project = self.client.project.return_value
        self.client.project.side_effect = [subprocess.CalledProcessError(128, ["git", "private-arg"]), project]
        output = StringIO()
        serve(self.client, StringIO("\n".join(map(json.dumps, rpc))), output)
        unknown, failed, result = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(unknown["error"]["code"], -32601)
        self.assertEqual(failed["id"], 2)
        self.assertEqual(failed["error"]["code"], -32603)
        self.assertNotIn("private-arg", output.getvalue())
        self.assertEqual(result["result"]["cursor"], 1)
