"""One writer for a shared .NET consumer cache across workers and commands."""
from pathlib import Path
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.dependency_cache import cache_environment
from verrun.kernel import Blocked


class DependencyCacheTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "consumers"
        self.variables = {"NUGET_PACKAGES": "nuget", "DOTNET_CLI_HOME": "dotnet"}

    def use(self, variables=None, *, cache=None, cancel=None, timeout=0):
        cfg = {"quality": {"cache_env": variables or self.variables}, "verrun": {"timeout_seconds": timeout}}
        return cache_environment(cache or self.cache, cfg, SimpleNamespace(isolated=False), cancel)

    def test_another_build_cannot_write_shared_dotnet_directories(self):
        with self.use() as env:
            self.assertEqual(env, {k: str(self.cache / v) for k, v in self.variables.items()})
            self.assertTrue(all(Path(folder).is_dir() for folder in env.values()))
            for keys in (self.variables, "NUGET_PACKAGES", "DOTNET_CLI_HOME"):
                with self.assertRaisesRegex(Blocked, "Timed out"), self.use(keys):
                    self.fail("a second writer reached the build")
            with self.use(cache=self.root / "other"), self.use("MAVEN_REPO_LOCAL") as maven:
                self.assertEqual(maven["MAVEN_REPO_LOCAL"], str(self.cache))
        with self.use() as after:
            self.assertEqual(after, env)

    def test_cancel_during_contention_and_build_error_release_descriptors(self):
        stop = Event()
        with self.assertRaisesRegex(ValueError, "fixture"), self.use():
            with patch("verrun.dependency_cache.time.sleep", side_effect=lambda _: stop.set()):
                with self.assertRaisesRegex(Blocked, "Cancelled"), self.use(cancel=stop, timeout=10):
                    self.fail("cancelled build started")
            raise ValueError("fixture")
        with self.use():
            pass

    def test_linked_consumer_directory_and_subfolder_refused(self):
        outside = self.root / "other"
        outside.mkdir()
        self.cache.symlink_to(outside)
        with self.assertRaisesRegex(Blocked, "dependency cache"), self.use():
            self.fail("linked cache used")
        self.assertEqual(list(outside.iterdir()), [])
        self.cache.unlink()
        self.cache.mkdir()
        (self.cache / "nuget").symlink_to(outside)
        with self.assertRaisesRegex(Blocked, "cannot be a link"), self.use():
            self.fail("linked folder used")
        self.assertEqual(list(outside.iterdir()), [])
