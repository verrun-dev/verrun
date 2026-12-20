"""The profile adapter cannot start its own build processes."""
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun.build_profiles import build_profile


class BuildProfilesTest(unittest.TestCase):
    def test_probe_stays_inside_selected_executor(self):
        env = {}
        execution = Mock()
        execution.run.return_value.stdout = 'tool 7\nnext'
        runner = Mock()
        with tempfile.TemporaryDirectory() as root:
            home = Path(root) / 'home'
            detail = build_profile(['./build'], ['maven']).configure(
                env, None, home, home, home, execution, runner)
            self.assertEqual((home.parent / 'settings.xml').read_text(), '<settings/>\n')
        self.assertEqual(execution.run.call_args.args[0], ['mvn', '-version'])
        self.assertIs(execution.run.call_args.kwargs['runner'], runner)
        runner.assert_not_called()
        self.assertEqual(detail['maven'], 'tool 7')
        self.assertEqual(env['MAVEN_SKIP_RC'], 'true')

    def test_unknown_commands_are_neutral(self):
        env = {}
        profile = build_profile(['my-tool'])
        execution = Mock()
        profile.configure(env, None, None, None, None, execution, Mock())
        self.assertEqual(env, {})
        execution.run.assert_not_called()
        self.assertEqual(profile.summary(['output', 'first\nsecond'], 1), ['second'])
