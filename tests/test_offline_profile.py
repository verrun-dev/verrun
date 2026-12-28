"""An isolated Maven profile belongs to this checkout and these exact tool inputs."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.kernel import Blocked
from verrun.verification.isolated_java import VARIABLE, configure_profile, plan, stage


class OfflineProfileTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "home"
        self.home.mkdir(mode=0o700)
        self.project = self.base / "repo"
        self.cache = self.project / ".verrun/local/cache/consumers"
        self.cache.mkdir(parents=True)
        self.jar = self.cache / "example.jar"
        self.jar.write_bytes(b"version1")
        self.jdk = self.base / "java"
        self.maven = self.base / "apache-maven"
        for tool in (self.jdk / "bin/java", self.jdk / "bin/javac", self.maven / "bin/mvn"):
            tool.parent.mkdir(parents=True, exist_ok=True)
            tool.write_bytes(b"synthetic tool")
            tool.chmod(0o700)
        (self.jdk / "release").write_text('JAVA_VERSION="21.0.7"\n')
        self.options = {"java_versions": [21], "cache_env": "MAVEN_REPO_LOCAL",
                        "red": {"argv": ["mvn", "test"]}, "checks": [{"argv": ["mvn", "clean", "verify"]}]}
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": "",
                                                  "JAVA_HOME": str(self.jdk), "MAVEN_HOME": str(self.maven)},
                                     clear=True))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected host process")))

    def configure(self, confirm, *, remove=False):
        return configure_profile(self.project, self.options, self.cache, confirm=confirm,
                               out=lambda message: None, remove=remove)

    def approve(self):
        consent = Mock(return_value=True)
        self.assertEqual(self.configure(consent), 0)
        consent.assert_called_once()

    def stage_tools(self, selection):
        private = self.base / "private"
        cache = private / "cache"
        cache.mkdir(parents=True)
        tools, digest = stage(selection, private, cache)
        self.assertTrue(tools.home(21).is_relative_to(private))
        self.assertTrue(tools.launcher.is_relative_to(private))
        self.assertEqual((cache / self.jar.name).read_bytes(), b"version1")
        self.assertTrue(digest)

    def test_other_project_directories_are_never_cache_inputs(self):
        self.cache = self.project / "other/cache/consumers"
        self.cache.mkdir(parents=True)
        (self.cache / "wrong.jar").write_bytes(b"other")
        with self.assertRaises(Blocked):
            self.configure(lambda _: True)

    def test_change_to_launcher_mode_after_approval_is_detected(self):
        self.approve()
        (self.maven / "bin/mvn").chmod(0o600)
        with self.assertRaises(Blocked):
            plan(self.project, self.options)

    def test_non_private_profile_or_malformed_record_is_rejected(self):
        self.approve()
        record, = (self.home / ".local/share/verrun/offline").glob("*.json")
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        record.chmod(0o644)
        with self.assertRaises(Blocked):
            plan(self.project, self.options)
        record.chmod(0o600)
        record.write_text("[]")
        with self.assertRaises(Blocked):
            plan(self.project, self.options)

    def test_sdkman_can_supply_the_required_major_when_the_default_is_newer(self):
        (self.jdk / "release").write_text('JAVA_VERSION="26.0"')
        alternate = self.home / ".sdkman/candidates/java/21.0.7-tem"
        (alternate / "bin").mkdir(parents=True)
        for name in ("java", "javac"):
            (alternate / "bin" / name).touch(mode=0o700)
        (alternate / "release").write_text('JAVA_VERSION="21.0.7"')
        self.approve()
        self.assertEqual(plan(self.project, self.options).home(21), alternate)

    def test_refusal_saves_nothing(self):
        self.assertEqual(self.configure(lambda _: False), 1)
        with self.assertRaises(Blocked):
            plan(self.project, self.options)
        self.assertFalse(any(p.is_file() for p in self.home.rglob("*")))

    def test_approval_uses_saved_inputs_without_host_discovery(self):
        self.approve()
        del os.environ["JAVA_HOME"], os.environ["MAVEN_HOME"]
        self.stage_tools(plan(self.project, self.options))
        self.assertTrue((self.home / ".local/share/verrun/offline").is_dir())
        self.assertEqual([p for p in self.project.rglob("*") if p.is_file()], [self.jar])

    def test_other_checkout_with_same_name_does_not_inherit_approval(self):
        self.approve()
        other = self.base / "other" / self.project.name
        other.mkdir(parents=True)
        with self.assertRaises(Blocked):
            plan(other, self.options)

    def test_explicit_invalid_tool_directory_does_not_use_profile(self):
        self.approve()
        os.environ[VARIABLE] = str(self.base / "missing")
        with self.assertRaises(Blocked):
            plan(self.project, self.options)

    def test_modified_dependency_requires_a_new_approval(self):
        self.approve()
        self.jar.write_bytes(b"version2")
        with self.assertRaises(Blocked):
            plan(self.project, self.options)

    def test_modified_dependency_after_preview_is_refused_at_copy(self):
        self.approve()
        selection = plan(self.project, self.options)
        self.jar.write_bytes(b"version2")
        with self.assertRaises(Blocked):
            self.stage_tools(selection)

    def test_incorrect_jdk_version_is_rejected(self):
        (self.jdk / "release").write_text('JAVA_VERSION="17.0.1"\n')
        with self.assertRaises(Blocked):
            self.configure(lambda _: True)

    def test_linked_cache_input_is_rejected_even_if_its_bytes_match(self):
        self.approve()
        other = self.base / "external.jar"
        self.jar.rename(other)
        self.jar.symlink_to(other)
        with self.assertRaises(Blocked):
            plan(self.project, self.options)
        with self.assertRaises(Blocked):
            self.configure(lambda _: True)

    def test_removing_profile_preserves_dependencies_and_tools(self):
        self.approve()
        self.assertEqual(self.configure(lambda _: True, remove=True), 0)
        with self.assertRaises(Blocked):
            plan(self.project, self.options)
        self.assertEqual(self.jar.read_bytes(), b"version1")
        self.assertTrue((self.jdk / "bin/java").is_file())
        self.assertTrue((self.maven / "bin/mvn").is_file())


if __name__ == "__main__":
    unittest.main()
