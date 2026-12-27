"""Isolated JDK selection, sandbox boundaries and stable build evidence, without launching tools."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_execution import BuildPermit, IsolatedExecution, setup_digest
from verrun.kernel import Blocked
from verrun.quality import Quality
from verrun.verification.isolated_java import VARIABLE, plan


class OfflineJavaTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(temp).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.tools = self.base / "tools"
        self.enterContext(patch.dict(os.environ, {VARIABLE: str(self.tools), "JAVA_HOME": "/host/jdk"}))
        self.options = {"java_versions": [21], "cache_env": "MAVEN_REPO_LOCAL",
                        "red": {"argv": ["mvn"]}, "checks": [{"argv": ["mvn"]}]}
        self.cfg = {"quality": self.options}
        for path in ("jdk-21/bin/java", "jdk-21/bin/javac", "maven/bin/mvn"):
            tool = self.tools / path
            tool.parent.mkdir(parents=True, exist_ok=True)
            tool.write_text("synthetic")
            tool.chmod(0o700)
        self.release = self.tools / "jdk-21/release"
        self.release.write_text('JAVA_VERSION="21.0.7"\n')
        self.package = self.tools / "repository/org/example.pom"
        self.package.parent.mkdir(parents=True)
        self.package.write_text("v1")
        self.enterContext(patch.object(IsolatedExecution, "available", return_value=True))
        self.result = SimpleNamespace(code=0, stderr='openjdk version "21.0.7"', stdout="")
        self.runner = self.enterContext(patch("verrun.quality.run_process", return_value=self.result))

    def executor(self, system="linux"):
        self.enterContext(patch.object(sys, "platform", system))
        executor = IsolatedExecution(self.base)
        self.addCleanup(executor.cleanup)
        executor.provision(plan(self.root, self.options))
        return executor

    def quality(self, executor, mode="isolated"):
        permit = BuildPermit(self.root, "F001", setup_digest(self.cfg), "test", mode) if mode else None
        return Quality(self.cfg, executor.cache, root=self.root, task_id="F001", execution=executor,
                       require_permit=True, permit=permit)

    def test_preview_refuses_host_paths_and_wrong_version_without_processes(self):
        for value in ("", "relative", str(self.root), str(self.base)):
            with self.subTest(value=value), patch.dict(os.environ, {VARIABLE: value}), self.assertRaises(Blocked):
                plan(self.root, self.options)
        self.release.write_text('JAVA_VERSION="17"')
        with self.assertRaisesRegex(Blocked, "Wrong Java"):
            plan(self.root, self.options)
        self.runner.assert_not_called()

    def test_linked_and_special_files_are_refused_in_preview_and_again_at_staging(self):
        executor = IsolatedExecution(self.base)
        self.addCleanup(executor.cleanup)
        selected = plan(self.root, self.options)
        other = self.package.with_name("unexpected")
        for make in (lambda: other.symlink_to(self.root), lambda: other.hardlink_to(self.release),
                     lambda: os.mkfifo(other)):
            make()
            with self.assertRaises(Blocked):
                plan(self.root, self.options)
            other.unlink()
        self.package.unlink()
        self.package.symlink_to(self.release)
        with self.assertRaises(Blocked):
            executor.provision(selected)
        self.runner.assert_not_called()

    def test_missing_and_local_permissions_rejected_and_wrong_vm_never_falls_back(self):
        executor = self.executor()
        for mode in (None, "local"):
            with self.assertRaises(Blocked):
                self.quality(executor, mode).runtimes(self.root, [21])
        self.runner.assert_not_called()
        self.result.stderr = 'openjdk version "17"'
        with self.assertRaisesRegex(Blocked, "verify isolated JDK 21"):
            self.quality(executor).runtimes(self.root, [21])
        self.assertFalse(executor.javas)

    def test_only_private_copies_visible_to_sandbox_and_cache_is_read_only(self):
        for system in ("darwin", "linux"):
            with self.subTest(system=system):
                executor = self.executor(system)
                home = executor.tools.home(21)
                self.quality(executor).runtimes(self.root, [21])
                (argv, _), options = self.runner.call_args
                self.assertEqual(argv[-2:], [str(home / "bin/java"), "-version"])
                self.assertEqual(options["env"]["JAVA_HOME"], str(home))
                self.assertNotIn(str(self.tools), repr(self.runner.call_args))
                self.assertNotIn("/host/jdk", repr(self.runner.call_args))
                if system == "darwin":
                    self.assertIn("TOOLS=" + str(executor.tools.root), argv)
                    self.assertIn("INPUT0=" + str(executor.cache), argv)
                    self.assertIn('(allow file-read* (subpath (param "INPUT0")))', argv[argv.index("-p") + 1])
                    self.assertNotIn("CACHE=" + str(executor.cache), argv)
                else:
                    for path in (executor.tools.root, executor.cache):
                        self.assertEqual(argv[argv.index(str(path)) - 1], "--ro-bind")
                    self.assertIn("--unshare-all", argv)

    def test_identity_tracks_tool_and_dependency_content_across_fresh_copies(self):
        def identity():
            executor = self.executor()
            executor.program = sys.executable
            result = self.quality(executor).runtime_identity(self.root)
            self.assertNotIn(str(executor.scratch_root), str(result))
            return result
        first = identity()
        self.assertEqual(identity(), first)
        self.package.write_text("v2")
        second = identity()
        self.assertNotEqual(first, second)
        (self.tools / "jdk-21/bin/javac").write_text("different build")
        self.assertNotEqual(second, identity())
