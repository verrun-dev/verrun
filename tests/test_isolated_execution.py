"""Exercise the checked sandbox arguments without starting external build tools."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import build_execution as execution
from verrun.core import Blocked


class IsolationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.work = self.base / 'candidate") (allow default)'
        self.work.mkdir()
        self.old = self.base / "original.py"
        self.old.write_text("before")
        self.runner = Mock()
        # Resolve test commands without assuming how the host packages coreutils or Git.
        self.bin = self.base / "tools"
        self.bin.mkdir()
        for name in ("echo", "git"):
            tool = self.bin / name
            tool.write_text("#!/bin/sh\nexit 1\n")
            tool.chmod(0o700)

    def create(self, system):
        self.enterContext(patch.object(execution.sys, "platform", system))
        self.enterContext(patch.object(execution.IsolatedExecution, "available", return_value=True))
        backend = execution.IsolatedExecution(self.base)
        backend.commands = (str(self.bin),)
        self.addCleanup(backend.cleanup)
        temporary = self.enterContext(backend.scratch("verrun-check-"))
        home, tmp = temporary / "home", temporary / "tmp"
        home.mkdir()
        tmp.mkdir()
        self.env = {"HOME": str(home), "TMPDIR": str(tmp), "PATH": str(self.work),
                    "API_KEY": "credential", "LD_PRELOAD": "untrusted", "EXEC_CACHE": str(backend.cache)}
        return backend

    def command(self, backend, argv=None, label="TEST"):
        result = backend.run(argv or ["echo", "hello"], self.work, runner=self.runner,
                             env=self.env, label=label, timeout=60)
        self.assertIs(result, self.runner.return_value)
        (wrapped, _), options = self.runner.call_args
        self.assertNotIn("API_KEY", options["env"])
        self.assertNotIn("LD_PRELOAD", options["env"])
        self.assertNotIn(str(self.work), options["env"]["PATH"])
        self.assertEqual(options["env"]["EXEC_CACHE"], str(backend.cache))
        self.assertEqual(options["timeout"], 60)
        self.assertEqual(options["label"], label)
        self.assertTrue(options["quiescent"])
        return wrapped

    def test_macos_denies_by_default_and_never_interpolates_paths_into_profile(self):
        backend = self.create("darwin")
        self.assertTrue(backend.isolated)
        self.assertEqual(backend.mode, "isolated")
        argv = self.command(backend)
        self.assertEqual(argv[0], "/usr/bin/sandbox-exec")
        profile = argv[argv.index("-p") + 1]
        self.assertIn("(deny default)", profile)
        self.assertNotIn("(allow default)", profile)
        self.assertNotIn("(allow network", profile)
        self.assertNotIn(str(self.work), profile)
        self.assertIn("WORK=" + str(self.work), argv)
        self.assertIn("CACHE=" + str(backend.cache), argv)
        self.assertIn("file-write*", profile)
        self.assertNotIn(str(self.old), " ".join(argv))

    def test_linux_mounts_only_declared_inputs_and_scopes_writes(self):
        backend = self.create("linux")
        argv = self.command(backend, ["git", "diff", "--check", "--no-index", "--no-ext-diff", "--",
                                      str(self.old), str(self.work / "original.py")], "DIFF-1")
        self.assertEqual(argv[0], "/usr/bin/bwrap")
        for flag in ("--unshare-all", "--new-session", "--die-with-parent", "--cap-drop"):
            self.assertIn(flag, argv)
        self.assertNotIn("--share-net", argv)
        self.assertEqual([argv[i+1] for i, flag in enumerate(argv) if flag == "--bind"],
                         [str(self.work), str(Path(self.env["HOME"]).parent), str(backend.cache)])
        reads = [argv[i+1] for i, flag in enumerate(argv) if flag == "--ro-bind"]
        self.assertIn(str(self.old), reads)
        self.assertNotIn(str(self.base), reads)
        self.assertNotIn("/", reads)
        self.assertNotIn(str(Path.home()), reads)
        self.assertIn("--remount-ro", argv)

    def test_bad_executable_paths_and_scratch_escapes_are_blocked_before_start(self):
        backend = self.create("darwin")
        (self.work / "script").symlink_to(self.old)
        for program in ("../original.py", "./script", str(self.old), "unknown-command-in-workspace"):
            with self.subTest(program=program), self.assertRaises(Blocked):
                self.command(backend, [program])
        self.env["HOME"] = str(self.base)
        with self.assertRaises(Blocked):
            self.command(backend)
        self.runner.assert_not_called()

    def test_cache_link_and_forged_diff_arguments_cannot_grant_access(self):
        backend = self.create("darwin")
        with self.assertRaises(Blocked):
            self.command(backend, ["echo", "--no-index", "--no-ext-diff", "--",
                                   str(self.old), str(self.work / "original.py")], "DIFF-1")
        link = backend.cache / "unexpected"
        link.symlink_to(self.base)
        self.env["EXEC_CACHE"] = str(link)
        with self.assertRaises(Blocked):
            self.command(backend)
        self.runner.assert_not_called()

    def test_failure_does_not_retry_a_command_outside_the_sandbox(self):
        backend = self.create("linux")
        self.runner.side_effect = Blocked("cannot start")
        with self.assertRaisesRegex(Blocked, "cannot start"):
            self.command(backend)
        self.runner.assert_called_once()
        command = self.runner.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/bwrap")
        self.assertEqual(command[-2], str(self.base / "tools/echo"))
        backend.cleanup()
        self.assertFalse(backend.cache.exists())
        with self.assertRaises(Blocked):
            self.command(backend)
        self.runner.assert_called_once()

    def test_runtime_identity_does_not_probe_from_the_host(self):
        backend = self.create("darwin")
        backend.program = sys.executable  # the simulated platform's sandbox binary may be absent
        quality = Mock(cfg={"quality": {"checks": [], "red": {"argv": ["echo"]}}})
        identity = backend.runtime_identity(quality, self.work)
        self.assertIn("isolated", str(identity))
        self.assertIn("echo", str(identity))
        quality.local_runtime_identity.assert_not_called()

    def test_host_cache_and_link_blocked_before_an_outside_write(self):
        from verrun.quality import Quality
        backend = self.create("darwin")
        outside = self.base / "outside"
        cfg = {"quality": {"cache_env": {"BUILD_CACHE": "build"}}}
        with self.assertRaisesRegex(Blocked, "private dependency cache"):
            Quality(cfg, outside, execution=backend).process(["echo"], self.work, self.work, "CHECK")
        self.assertFalse(outside.exists())
        outside.mkdir()
        (backend.cache / "build").symlink_to(outside)
        with self.assertRaisesRegex(Blocked, "cannot be a link"):
            Quality(cfg, backend.cache, execution=backend).process(["echo"], self.work, self.work, "CHECK")
        with self.assertRaisesRegex(Blocked, "cannot probe host"):
            Quality({"quality": {"java_versions": [17]}}, execution=backend)

    def test_missing_backend_blocks_construction(self):
        with patch.object(execution.sys, "platform", "other"):
            self.assertFalse(execution.IsolatedExecution.available())
            with self.assertRaises(Blocked):
                execution.IsolatedExecution()


if __name__ == "__main__":
    unittest.main()
