"""verrun new --check and refine --check trust a record of verrun check only for this exact source.

The repository is the fixture in fixtures/python-project. Every process is real: Git, python3 and the engine's
unittest runner. A passing verrun check writes the record; then one tracked source file changes, and the gate before
the first model call must run the checks once, because a passed record of another source says nothing about this one.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import baseline_cache, check, precheck, readiness
from verrun import main as app
from verrun.build_execution import BuildPermit, setup_digest
from verrun.core import Blocked, load_config

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
PASS_LINE = "[CHECK] Project checks pass on the source · "


class TrustsOnlyThisSource(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        self.local = self.root / self.cfg["verrun"]["local_directory"]
        self.cache = self.local / "cache/consumers"
        answer = readiness.read(self.root, self.cfg, self.local)
        self.assertEqual(answer[0], "current", answer)
        self.assertTrue(answer[1]["passed"], "the real verrun check passed and recorded it")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def check(self):
        """verrun check as a person runs it. No provider may be built or started, and nothing may be asked."""
        out, err = StringIO(), StringIO()
        never = AssertionError("verrun check called a provider or asked for an answer")
        with patch("verrun.main.Providers", side_effect=never), patch("verrun.providers.Providers.invoke", side_effect=never), \
                patch("verrun.main.terminal_confirm", side_effect=never), \
                patch("verrun.main.model_confirm", side_effect=never), \
                patch("verrun.main.terminal_answer", side_effect=never), redirect_stdout(out), redirect_stderr(err):
            code = app.main(["check"], self.root)
        return code, out.getvalue() + err.getvalue()

    def gate(self, quality=None):
        """The gate before the first model call, with the real check.run counted."""
        lines = []
        out, err = StringIO(), StringIO()
        with patch.object(check, "run", wraps=check.run) as run, redirect_stdout(out), redirect_stderr(err):
            going_on = precheck.gate(self.root, self.cfg, self.local, self.cache, {"kind": "bug"}, "F001", lines.append,
                                     quality=quality)
        return going_on, run.call_count, lines

    def fresh(self):
        ok, runs, lines = self.gate()
        self.assertEqual((ok, runs), (True, 1), lines)
        self.assertTrue(lines[-1].startswith(PASS_LINE), lines)
        self.assertNotIn("cache hit", " ".join(lines))


class ChangedSourceTest(TrustsOnlyThisSource):
    def test_a_changed_tracked_source_file_means_one_run_of_the_checks(self):
        path = self.root / "src/calc.py"
        path.write_text(path.read_text() + "\n# changed\n")
        answer = readiness.read(self.root, self.cfg, self.local)
        self.assertEqual((answer[0], answer[2]), ("stale", [readiness.SOURCE_REASON]), answer)
        self.assertTrue(answer[1]["passed"])
        going_on, calls, lines = self.gate()
        self.assertTrue(going_on, lines)
        self.assertEqual(calls, 1, "[F080 regression] a passed record of another source must not be trusted")
        self.assertIn("rechecking the working tree", lines[0])
        self.assertEqual([line.startswith(PASS_LINE) for line in lines], [False, True],
                         "[F080 regression] the one real run says its pass line once: " + repr(lines))
        answer = readiness.read(self.root, self.cfg, self.local)
        self.assertEqual(answer[0], "current", "[F080 regression] the run rewrote the record for the changed source")
        self.assertTrue(answer[1]["passed"])

    def test_same_files_but_another_commit_or_untracked_workspace_need_a_new_build(self):
        self.git("commit", "--allow-empty", "-qm", "same files")
        self.fresh()
        (self.root / "src/extra.py").write_text("# local\n")
        self.fresh()
        self.git("add", "src/extra.py")
        self.fresh()

    def test_source_changed_during_restore_requires_a_fresh_run(self):
        real = baseline_cache.restore

        def changed(*args):
            result = real(*args)
            (self.root / "src/extra.py").write_text("# changed during restore\n")
            return result

        with patch.object(baseline_cache, "restore", side_effect=changed) as restore:
            self.fresh()
        restore.assert_called_once()

    def test_policy_changed_during_build_is_not_a_pass_for_either_policy(self):
        with patch.object(baseline_cache, "policy_digest", side_effect=["before", "after"]):
            code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("policy changed during the checks", output)
        self.assertFalse(readiness.read(self.root, self.cfg, self.local)[1]["passed"])


class UnchangedSourceTest(TrustsOnlyThisSource):
    def test_an_unchanged_source_means_no_run(self):
        with patch.object(baseline_cache, "restore", wraps=baseline_cache.restore) as restore:
            going_on, calls, lines = self.gate()
        restore.assert_called_once()
        self.assertFalse(restore.call_args.args[2].exists(), "the private evidence copy was removed")
        self.assertTrue(going_on, lines)
        self.assertEqual(calls, 0, "a validated baseline is trusted")
        self.assertIn("[CHECK] Baseline cache hit", lines[0])

    def test_explicit_check_runs_again_and_its_latest_failure_wins_over_a_cached_pass(self):
        with patch.object(baseline_cache, "restore", side_effect=AssertionError("explicit check reused evidence")):
            self.assertEqual(self.check()[0], 0)
            with patch.object(check.TreeQuality, "green", return_value=[
                    {"gate": "UNITTEST", "passed": False, "reason": "synthetic failure"}]):
                self.assertEqual(self.check()[0], 1)
        self.assertFalse(readiness.read(self.root, self.cfg, self.local)[1]["passed"])
        self.fresh()

    def test_missing_check_permission_is_refused_before_any_tool_probe_even_on_a_hit(self):
        permit = BuildPermit(self.root, "F001", setup_digest(self.cfg), "one-command",
                             allowed_operations=frozenset({"probe"}))
        quality = check.Quality(self.cfg, self.cache, root=self.root, task_id="F001", permit=permit)
        with patch.object(quality, "runtime_identity", side_effect=AssertionError("probe")):
            with self.assertRaisesRegex(Blocked, "does not cover check"):
                self.gate(quality)

    def test_damaged_summary_or_evidence_does_not_hide_a_fresh_run(self):
        path = readiness.location(self.local)
        record = json.loads(path.read_text())
        record["checks"] = []
        path.write_text(json.dumps(record))
        self.fresh()
        evidence, = (self.local / "cache/baseline").glob("*/evidence/UNITTEST-tests/*.xml")
        evidence.write_text("damaged")
        self.fresh()

    def test_different_policy_and_missing_runtime_are_misses(self):
        with patch.object(baseline_cache, "policy_digest", return_value="another-policy"):
            self.fresh()
        with patch.object(check.Quality, "runtime_identity", return_value=[{"python3": [None, None]}, {}]):
            self.fresh()
        self.assertNotIn("precheck", readiness.read(self.root, self.cfg, self.local)[1])

    def test_extra_jdk_can_be_discovered_but_never_stands_in_for_a_required_one(self):
        self.cfg["quality"]["java_versions"] = [11, 21]
        homes = {}
        for version in (26, 11, 21):
            home = self.root.parent / f"jdk-{version}"
            java = home / "bin/java"
            java.parent.mkdir(parents=True)
            java.write_bytes(b"synthetic")
            java.chmod(0o700)
            homes[version] = [str(home), str(version), java.stat().st_mtime_ns]
        tool = Path(sys.executable)
        programs = {"python3": [str(tool), tool.stat().st_mtime_ns]}
        with patch.object(check.Quality, "runtime_identity", return_value=[programs, homes]), \
                patch.object(check.Quality, "runtimes", return_value={}):
            self.fresh()
            self.assertEqual(self.gate()[:2], (True, 0))
            del homes[11]
            self.fresh()
            self.assertNotIn("precheck", readiness.read(self.root, self.cfg, self.local)[1])

    def test_replaced_program_bytes_with_the_same_path_and_timestamp_are_not_a_hit(self):
        tool = self.root.parent / "program"
        tool.write_bytes(b"first")
        tool.chmod(0o700)
        with patch.object(check.Quality, "runtime_identity", return_value=[{"python3": [str(tool), 1]}, {}]):
            self.fresh()
            self.assertEqual(self.gate()[:2], (True, 0))
            tool.write_bytes(b"other")
            self.fresh()

    def test_explicitly_allowed_skips_pass_the_live_check_but_are_never_replayed(self):
        self.cfg["strictness"] = {"allow_skipped_tests": True}
        test = self.root / "tests/test_calc.py"
        test.write_text(test.read_text() + '\n    @unittest.skip("optional")\n    def test_old(self): pass\n')
        self.fresh()
        self.assertNotIn("precheck", readiness.read(self.root, self.cfg, self.local)[1])
        self.fresh()


if __name__ == "__main__":
    unittest.main()
