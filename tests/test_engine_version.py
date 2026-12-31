"""Version information belongs to the running engine, regardless of the caller's checkout."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import __version__, commands, metrics
from verrun.cli_commands import engine_version


class VersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                                     HOME=str(self.tmp), TERM="xterm"))
        self.prefix = f"verrun {__version__}"

    def version(self, flag="--version", terminal=False):
        out = StringIO()
        with patch.object(out, "isatty", return_value=terminal), redirect_stdout(out), self.assertRaises(SystemExit) as done:
            commands.build_parser().parse_args([flag])
        self.assertEqual(done.exception.code, 0)
        return out.getvalue().rstrip("\n")

    def test_piped_version_stays_exact_and_other_commands_do_not_probe_the_engine(self):
        with patch.object(engine_version, "details", side_effect=AssertionError("unexpected probe")):
            self.assertEqual(self.version(), self.prefix)
            commands.build_parser().parse_args(["status"])

    def test_unknown_setting_identifies_the_loaded_engine_before_editing_the_project(self):
        from contextlib import redirect_stderr
        from verrun import main as app
        shared = self.tmp / ".verrun/verrun.toml"
        shared.parent.mkdir()
        source = (Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml").read_text()
        config = source.replace("[classification]", "[classification]\nproduction_sourcess = []")
        shared.write_text(config)
        err = StringIO()
        with patch.object(app.initialize, "target_root", return_value=self.tmp), patch.object(app, "use"), \
                patch.object(sys, "argv", ["verrun", "check"]), redirect_stderr(err), \
                patch.object(engine_version, "ENGINE", Path("/other/venv/\x1b[1mverrun")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected process")), \
                self.assertRaises(SystemExit) as done:
            app.run()
        self.assertEqual(done.exception.code, 1)
        self.assertIn("Unknown setting [classification].production_sourcess", err.getvalue())
        self.assertIn(f"Running {self.prefix} · engine {metrics.engine_identity()}", err.getvalue())
        self.assertIn("/other/venv/", err.getvalue())
        self.assertNotIn("\x1b[1mverrun", err.getvalue())
        self.assertIn("type -a verrun", err.getvalue())
        self.assertEqual(shared.read_text(), config)

    def test_checkout_uses_the_engines_branch_and_commit_even_from_another_repository(self):
        repo = self.tmp / "engine"
        package = repo / "src/verrun"
        package.mkdir(parents=True)

        def git(folder, *args):
            return subprocess.check_output(["git", *args], cwd=folder, text=True,
                                           env=engine_version.core.git_environment()).strip()

        git(repo, "init", "-q", "--template=", "-b", "codex/test")
        git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
            "commit", "--allow-empty", "-qm", "engine")
        short = git(repo, "rev-parse", "--short=8", "HEAD")
        caller = self.tmp / "caller"
        caller.mkdir()
        git(caller, "init", "-q", "--template=", "-b", "wrong-branch")
        with patch.object(engine_version, "ENGINE", package), chdir(caller), \
                patch.dict(os.environ, GIT_DIR=str(caller / ".git")):
            shown = self.version(terminal=True)
            self.assertIn(f"{self.prefix} ({short} · codex/test · policy ", shown)
            self.assertRegex(shown, r"policy [0-9a-f]{8}\)$")
            self.assertEqual(self.version("--version-details"), shown)
            git(repo, "checkout", "-q", "--detach")
            self.assertIn(f"{short} · detached", self.version(terminal=True))

    def test_wheel_never_looks_up_the_callers_repository_and_reports_policy_changes(self):
        with patch.object(engine_version, "ENGINE", self.tmp / "site-packages/verrun"), \
                patch.object(engine_version.commit, "text", side_effect=AssertionError("no Git on wheel")):
            shown = self.version("--version-details")
            self.assertIn(f"wheel · engine {metrics.engine_identity()}", shown)
            with patch.object(engine_version.rules, "guarded_sources", return_value={"guard": "different"}):
                self.assertNotEqual(self.version("--version-details"), shown)
            with patch.object(engine_version.rules, "prompt_hashes", return_value={"prompt": "different"}):
                self.assertEqual(self.version("--version-details"), shown)

    def test_missing_git_and_unreadable_policy_are_not_misreported_as_a_specific_version_of_the_rules(self):
        package = self.tmp / "src/verrun"
        (self.tmp / ".git").mkdir()
        with patch.object(engine_version, "ENGINE", package), \
                patch.object(engine_version.commit, "text", side_effect=FileNotFoundError), \
                patch.object(engine_version.rules, "guarded_sources", side_effect=OSError):
            self.assertIn("source · engine ", self.version(terminal=True))
            self.assertIn("policy unavailable", self.version(terminal=True))
