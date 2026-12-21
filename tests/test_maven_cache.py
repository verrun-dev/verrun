"""Synthetic Maven setup and version probe tests."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun.build_execution import IsolatedExecution, LocalExecution
from verrun.build_profiles import build_profile
from verrun.core import Blocked
from verrun.technologies import maven


class MavenCacheTest(unittest.TestCase):
    def test_proposal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = ["pom.xml", "src/test/java/AppTest.java"]
            for name, content in zip(files, ["<project/>", "class AppTest {}"]):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(content)
            proposal = maven.recognise(root, files, lambda name: (root / name).read_text(), "demo", files)
            self.assertIn('cache_env = "MAVEN_REPO_LOCAL"', proposal["text"])

    def test_unsafe_paths_block_before_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runner = Mock()
            for repo in ["/cache/with space", "/cache/*", "/cache/[abc]", "/cache/../other"]:
                with self.subTest(repo=repo), self.assertRaises(Blocked):
                    build_profile(["mvn"], ["maven"]).configure(
                        {"MAVEN_REPO_LOCAL": repo}, None, root / "home", root, root, LocalExecution(), runner)
            runner.assert_not_called()

    def test_settings_are_private_and_never_follow_links(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "existing"
            target.write_text("private settings")
            (root / "settings.xml").symlink_to(target)
            runner = Mock()
            profile = build_profile(["mvn"], ["maven"])
            with self.assertRaises(Blocked):
                profile.configure({}, None, root / "home", root, root, LocalExecution(), runner)
            self.assertEqual(target.read_text(), "private settings")
            with self.assertRaises(Blocked):
                profile.configure({}, None, root / "unsafe folder/home", root, root, LocalExecution(), runner)
            runner.assert_not_called()

    def test_isolated_environment_keeps_only_validated_maven_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            execution = IsolatedExecution.__new__(IsolatedExecution)
            execution.scratch_root = root
            execution.cache = root / "cache"
            execution.commands = ("/bin",)
            for path in (execution.cache, root / "run/home", root / "run/tmp"):
                path.mkdir(parents=True)
            env = {"HOME": str(root / "run/home"), "TMPDIR": str(root / "run/tmp"),
                   "MAVEN_REPO_LOCAL": str(execution.cache)}
            runner = Mock(return_value=Mock(code=0, stdout="Maven\n"))
            build_profile(["mvn"], ["maven"]).configure(
                env, None, root / "run/home", root / "run/tmp", root, execution=LocalExecution(), runner=runner)
            clean, _ = execution._environment(env, root / "work")
            self.assertEqual(clean["MAVEN_ARGS"], f"-s {root}/run/settings.xml -Dmaven.repo.local={execution.cache}")
            self.assertEqual(clean["MAVEN_SKIP_RC"], "true")
            env["MAVEN_ARGS"] = "-s /user/settings.xml"
            with self.assertRaises(Blocked):
                execution._environment(env, root / "work")

    def test_local_probes_are_scoped_and_invalidated(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ["bin/mvn", "jdk/bin/java"]:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("launcher")
                path.chmod(0o755)
            env = {"PATH": str(root / "bin"), "JAVA_HOME": str(root / "jdk"), "MAVEN_REPO_LOCAL": "/cache/m2"}
            runner = Mock(return_value=Mock(code=0, stdout="Apache Maven 3.9\n"))
            execution = LocalExecution()
            profile = build_profile(["mvn"], ["maven"])

            def configure(executor):
                return profile.configure(dict(env), None, root / "home", root, root, executor, runner)

            self.assertEqual(configure(execution)["maven"], "Apache Maven 3.9")
            configure(execution)
            self.assertEqual(runner.call_count, 1)
            configure(LocalExecution())
            self.assertEqual(runner.call_count, 2)
            (root / "jdk/bin/java").write_text("changed java")
            configure(execution)
            self.assertEqual(runner.call_count, 3)
            (root / "bin/mvn").write_text("changed launcher")
            runner.return_value.code = 1
            configure(execution)
            configure(execution)
            self.assertEqual(runner.call_count, 5)

    def test_isolated_probes_are_never_cached(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ["bin/mvn", "jdk/bin/java"]:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("launcher")
                path.chmod(0o755)
            execution = IsolatedExecution.__new__(IsolatedExecution)
            runner = Mock(return_value=Mock(code=0, stdout="Maven\n"))
            execution.run = runner
            env = {"PATH": str(root / "bin"), "JAVA_HOME": str(root / "jdk")}
            profile = build_profile(["mvn"], ["maven"])
            for _ in range(2):
                profile.configure(dict(env), None, root / "home", root, root, execution, runner)
            self.assertEqual(runner.call_count, 2)
            profile.configure(env, None, root / "home", root, root, execution, runner)
            self.assertEqual(env["MAVEN_ARGS"], f"-s {root}/settings.xml")
            self.assertEqual((root / "settings.xml").read_text(), "<settings/>\n")


if __name__ == "__main__":
    unittest.main()
