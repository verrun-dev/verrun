"""The profile adapter cannot start its own build processes."""
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun.build_profiles import build_profile, java_runtimes


class BuildProfilesTest(unittest.TestCase):
    def test_gradle_managed_jdks_are_discovered(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            linux = home / '.gradle/jdks/temurin-17/bin/java'
            mac = home / '.gradle/jdks/temurin-21/Contents/Home/bin/java'
            for java in (linux, mac):
                java.parent.mkdir(parents=True)
                java.touch()

            def probe(argv, cwd):
                version = {str(linux): 17, str(mac): 21}.get(argv[0])
                return Mock(code=0 if version else 1, stdout='', stderr=f'openjdk version "{version}"')

            with patch('pathlib.Path.home', return_value=home), \
                    patch('verrun.providers.environment', return_value={}), \
                    patch('verrun.build_profiles.shutil.which', return_value=None), \
                    patch('verrun.providers.metadata', side_effect=probe):
                runtimes = java_runtimes(home / 'project', [17, 21])
            self.assertEqual(runtimes, {
                17: (linux.resolve().parent.parent, 'openjdk version "17"'),
                21: (mac.resolve().parent.parent, 'openjdk version "21"'),
            })

    def test_configured_jdk_wins_without_probing_other_locations(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            java = home / 'configured/bin/java'
            java.parent.mkdir(parents=True)
            java.touch()
            other = home / '.gradle/jdks/other/bin/java'
            other.parent.mkdir(parents=True)
            other.touch()
            with patch('pathlib.Path.home', return_value=home), \
                    patch('verrun.providers.environment', return_value={}), \
                    patch('verrun.providers.metadata', return_value=Mock(
                        code=0, stdout='openjdk version "21"', stderr='')) as probe:
                runtimes = java_runtimes(home / 'project', [21], {'21': java.parent.parent})
            self.assertEqual(runtimes[21][0], java.resolve().parent.parent)
            probe.assert_called_once_with([str(java), '-version'], home / 'project')

    def test_gradle_search_is_bounded_and_ignores_project_cache(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            project = home / 'project'
            hidden = project / '.gradle/jdks/hidden/bin/java'
            deep = home / '.gradle/jdks/a/b/c/bin/java'
            nested = home / '.gradle/jdks/nested/jdk/Contents/Home/bin/java'
            for java in (hidden, deep, nested):
                java.parent.mkdir(parents=True)
                java.touch()
            (home / '.gradle/jdks/project-link').symlink_to(project / '.gradle', target_is_directory=True)

            def probe(argv, cwd):
                return Mock(code=0 if argv[0] == str(nested) else 1,
                            stdout='openjdk version "23"', stderr='')

            with patch('pathlib.Path.home', return_value=home), \
                    patch('verrun.providers.environment', return_value={}), \
                    patch('verrun.build_profiles.shutil.which', return_value=None), \
                    patch('verrun.providers.metadata', side_effect=probe) as metadata:
                runtimes = java_runtimes(project, [23])
            self.assertEqual(runtimes[23][0], nested.resolve().parent.parent)
            self.assertNotIn(str(hidden), [call.args[0][0] for call in metadata.call_args_list])
            self.assertNotIn(str(deep), [call.args[0][0] for call in metadata.call_args_list])

    def test_gradle_jdk_must_report_a_successful_version(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            java = home / '.gradle/jdks/jdk/bin/java'
            java.parent.mkdir(parents=True)
            java.touch()
            with patch('pathlib.Path.home', return_value=home), \
                    patch('verrun.providers.environment', return_value={}), \
                    patch('verrun.build_profiles.shutil.which', return_value=None), \
                    patch('verrun.providers.metadata', return_value=Mock(
                        code=1, stdout='', stderr='openjdk version "21"')):
                self.assertNotIn(21, java_runtimes(home / 'project', [21]))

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
