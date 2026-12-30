"""The two host precheck passes can share version text for the same JDK and environment."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_profiles import java_runtimes, precheck_java_versions


class PrecheckJavaVersions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "jdk"
        self.java = self.home / "bin/java"
        self.java.parent.mkdir(parents=True)
        self.java.write_bytes(b"\x7fELFsynthetic")
        suffix = ".dylib" if sys.platform == "darwin" else ".so"
        self.vm = self.home / "lib/server" / ("libjvm" + suffix)
        for item in (self.vm, self.home / "release", self.home / "lib/modules",
                     self.home / "lib" / ("libjava" + suffix), self.home / "lib" / ("libjli" + suffix)):
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_text("fixture")
        self.env = {"PATH": "/first"}
        self.enterContext(patch("verrun.providers.environment", return_value=self.env))
        self.run = self.enterContext(patch("verrun.providers.metadata", return_value=Mock(
            code=0, stdout="", stderr='openjdk version "21.0.1"')))

    def probe(self):
        return java_runtimes(self.root, [21], {"21": str(self.home)})[21]

    def test_only_shared_inside_one_restore(self):
        with precheck_java_versions():
            self.assertEqual(self.probe(), self.probe())
            self.assertEqual(self.run.call_count, 1)
        with precheck_java_versions():
            self.probe()
        self.probe()
        self.probe()
        self.assertEqual(self.run.call_count, 4)

    def test_version_is_queried_again_on_tool_or_environment_change(self):
        with precheck_java_versions():
            self.probe()
            for count, path in enumerate((self.vm, self.home / "release", self.java), start=2):
                path.write_bytes(path.read_bytes() + b" updated")
                self.probe()
                self.assertEqual(self.run.call_count, count)
            self.env["PATH"] = "/second"
            self.probe()
            self.env["JAVA_HOME"] = str(self.home)
            self.probe()
            self.assertEqual(self.run.call_count, 6)

    def test_wrapper_or_incomplete_installation_is_always_probed(self):
        with precheck_java_versions():
            self.java.write_bytes(b"#!/bin/sh")
            self.probe()
            self.probe()
            self.java.write_bytes(b"\x7fELFsynthetic")
            self.vm.unlink()
            self.probe()
            self.probe()
            self.assertEqual(self.run.call_count, 4)

    def test_changed_during_probe_is_never_cached(self):
        def change(*_):
            self.vm.write_text(self.vm.read_text() + ".")
            return self.run.return_value
        self.run.side_effect = change
        with precheck_java_versions():
            self.probe()
            self.probe()
        self.assertEqual(self.run.call_count, 2)

    def test_a_different_java_home_selection_is_probed_again(self):
        import shutil
        second = self.root / "alternate"
        shutil.copytree(self.home, second)
        with precheck_java_versions():
            self.assertEqual(self.probe()[0], self.home)
            actual = java_runtimes(self.root, [21], {"21": str(second)})
            self.assertEqual(actual[21][0], second)
            self.assertEqual(self.run.call_count, 2)

    def test_exception_drops_the_versions_of_the_previous_restore(self):
        with self.assertRaises(ValueError):
            with precheck_java_versions():
                self.probe()
                raise ValueError
        self.probe()
        self.assertEqual(self.run.call_count, 2)
