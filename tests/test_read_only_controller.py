"""The read-only protocol shows a fixed, small view of task state and can neither decide nor write."""
from io import StringIO
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from verrun import controller, main
from verrun.core import State

EVENTS = [{'from': 'BACKLOG', 'to': 'REFINING', 'at': '2026-12-24T10:00:00Z', 'note': 'private note'},
          {'from': 'REFINING', 'to': 'REFINED', 'at': '2026-12-24T10:05:00Z', 'note': 'token=abc', 'by': 'owner'}]
GATES = [{'gate': 'RED', 'passed': True, 'at': '2026-12-24T10:10:00Z', 'tests': 4, 'errors': 0, 'failures': 2,
          'skipped': 0, 'output': 'private output', 'command': ['python3', 'secret'], 'reason': 'private'},
         {'gate': 'SCOPE', 'passed': False, 'at': '2026-12-24T10:11:00Z', 'detail': 'private path'}]
STATUS = {'status_version': 1, 'id': 'F001', 'stage': 'REFINED', 'stop_code': 'approval_required',
          'needs_approval': 'baseline', 'title': 'private title', 'next': {'commands': ['verrun approve F001']},
          'model_calls': {'total': 3, 'by_stage': {'refine': 3}, 'approved': None}}


class ReadOnlyControllerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.local = self.root / 'local'
        self.tasks = {'F001': {'id': 'F001', 'kind': 'feature', 'priority': 2, 'title': 'private title'},
                      'F002': {'id': 'F002', 'kind': 'bug', 'priority': 1, 'body': 'private body'}}
        state = State(self.local / 'F001', self.tasks['F001'])
        state.data.update(stage='REFINED', events=[dict(event) for event in EVENTS],
                          gates=[dict(gate) for gate in GATES],
                          runs=[{'stage': 'refine', 'prompt': 'private'} for _ in range(3)])
        state.directory.mkdir(parents=True)
        state.save()
        self.flow = Mock(task=self.tasks['F001'], data=state.data, state=state)
        self.make_flow = Mock(return_value=self.flow)
        self.client = controller.ReadOnlyController(self.root, self.make_flow, Mock(return_value=None))
        self.client.project = Mock(return_value=({'tasks': self.tasks}, self.local))
        self.enterContext(patch('verrun.views.status', return_value=dict(STATUS)))

    def rpc(self, *requests):
        lines = [json.dumps({'jsonrpc': '2.0', 'id': number, 'method': method, 'params': params})
                 for number, (method, params) in enumerate(requests, 1)]
        output = StringIO()
        self.assertEqual(controller.serve(self.client, StringIO('\n'.join(lines) + '\n'), output), 0)
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([reply['id'] for reply in replies], list(range(1, len(requests) + 1)))
        return replies

    def result(self, method, params):
        reply, = self.rpc((method, params))
        self.assertNotIn('error', reply)
        return reply['result']

    def files(self):
        return {str(path.relative_to(self.root)): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in sorted(self.root.rglob('*')) if path.is_file()}

    def test_project_is_the_controllers_own(self):
        self.assertIs(controller.ReadOnlyController.project, controller.Controller.project)

    def test_list_shows_four_fields_per_task(self):
        result = self.result('list', {})
        self.assertEqual(set(result), {'schema_version', 'tasks'})
        self.assertEqual(result['schema_version'], 1)
        self.assertEqual(sorted(result['tasks'], key=lambda task: task['id']),
                         [{'id': 'F001', 'stage': 'REFINED', 'kind': 'feature', 'priority': 2},
                          {'id': 'F002', 'stage': 'BACKLOG', 'kind': 'bug', 'priority': 1}])

    def test_status_is_reduced_to_the_fixed_fields(self):
        result = self.result('status', {'task': 'F001'})
        self.assertEqual(set(result), {'schema_version', 'id', 'stage', 'stop_code', 'needs_approval', 'model_calls'})
        self.assertEqual((result['schema_version'], result['id'], result['stage']), (1, 'F001', 'REFINED'))
        self.assertIs(result['needs_approval'], True)
        self.assertIs(type(result['model_calls']), int)
        self.assertEqual(result['model_calls'], 3)
        self.assertTrue(result['stop_code'] is None or isinstance(result['stop_code'], str))

    def test_events_keep_the_cursor_and_drop_the_note(self):
        result = self.result('events', {'task': 'F001'})
        self.assertEqual(result, {'schema_version': 1, 'task': 'F001', 'stage': 'REFINED', 'cursor': 2,
                                  'events': [{key: event[key] for key in ('from', 'to', 'at')} for event in EVENTS]})
        later = self.result('events', {'task': 'F001', 'cursor': 1})
        self.assertEqual(later['events'], [{'from': 'REFINING', 'to': 'REFINED', 'at': '2026-12-24T10:05:00Z'}])
        self.assertEqual(self.result('events', {'task': 'F001', 'cursor': 2})['events'], [])

    def test_report_keeps_only_the_present_gate_fields(self):
        self.assertEqual(self.result('report', {'task': 'F001'}), {
            'schema_version': 1, 'task': 'F001', 'stage': 'REFINED',
            'gates': [{'gate': 'RED', 'passed': True, 'at': '2026-12-24T10:10:00Z', 'tests': 4, 'errors': 0,
                       'failures': 2, 'skipped': 0},
                      {'gate': 'SCOPE', 'passed': False, 'at': '2026-12-24T10:11:00Z'}]})

    def test_nothing_private_leaves_through_any_read(self):
        replies = self.rpc(('list', {}), ('status', {'task': 'F001'}), ('events', {'task': 'F001'}),
                           ('report', {'task': 'F001'}))
        self.assertNotIn('private', json.dumps(replies))
        self.assertNotIn('token=abc', json.dumps(replies))

    def test_deciding_and_previewing_methods_do_not_exist(self):
        decision = {'task': 'F001', 'kind': 'baseline', 'digest': 'a' * 64, 'decision': 'approve'}
        confirm = Mock(return_value=True)
        self.client.confirm = confirm  # even a host that wrongly supplied one is never asked
        replies = self.rpc(('approve', decision), ('approval', {'task': 'F001'}), ('diff', {'task': 'F001'}),
                           ('missing', {}))
        self.assertEqual([reply['error']['code'] for reply in replies], [-32601] * 4)
        self.assertTrue(all('result' not in reply for reply in replies))
        confirm.assert_not_called()
        self.flow.approve.assert_not_called()
        self.flow.grant.assert_not_called()
        self.assertEqual(State(self.local / 'F001', self.tasks['F001']).data['approvals'], {})

    def test_invalid_cursor_or_task_is_refused(self):
        bad = [{'task': 'F001', 'cursor': cursor} for cursor in (-1, 3, '1', 1.0, True, None)]
        replies = self.rpc(*[('events', params) for params in bad + [{'task': '../F001'}, {'task': 'F999'}, {}]])
        self.assertEqual([reply.get('error', {}).get('code') for reply in replies], [-32602] * len(replies))
        self.assertNotIn('private', json.dumps(replies))

    def test_repeated_reads_write_nothing(self):
        before = self.files()
        reads = [('list', {}), ('status', {'task': 'F001'}), ('events', {'task': 'F001'}),
                 ('events', {'task': 'F001', 'cursor': 1}), ('report', {'task': 'F001'}),
                 ('status', {'task': 'F002'}), ('report', {'task': 'F002'}), ('approve', {'task': 'F001'})]
        first = self.rpc(*reads)
        self.assertEqual(self.rpc(*reads), first)
        self.assertEqual(self.files(), before)
        self.assertFalse((self.local / 'F002').exists())

    def test_private_details_of_an_unreadable_checkout_stay_local(self):
        self.client.project.side_effect = OSError("private checkout path")
        reply, = self.rpc(("list", {}))
        self.assertEqual(reply["error"]["code"], -32602)
        self.assertNotIn("private", json.dumps(reply))

    def test_read_methods_refuse_unexpected_parameters_before_access(self):
        replies = self.rpc(("list", {"task": "F001"}), ("status", {"task": "F001", "decision": "approve"}),
                           ("report", {"task": "F001", "write": True}))
        self.assertEqual([r["error"]["code"] for r in replies], [-32602] * 3)
        self.client.project.assert_not_called()

    def test_command_line_has_a_read_only_switch(self):
        parser = main.build_parser()
        self.assertIs(parser.parse_args(['serve', '--stdio', '--read-only']).read_only, True)
        self.assertIs(parser.parse_args(['serve', '--stdio']).read_only, False)


if __name__ == '__main__':
    unittest.main()
