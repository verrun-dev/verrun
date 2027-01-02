"""Exercise the queue, build permit and isolated precheck with synthetic tools and process results."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import build_execution, initialize, main as app, precheck, quality
from verrun.core import Blocked, load_config
from verrun.intake import register
from verrun.provider_contract import ProcessResult
from verrun.verification.isolated_java import PREVIEW, VARIABLE


class IsolatedJavaQueue(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, self.tools = base / "project", base / "offline"
        self.local = self.root / ".verrun/local"
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}))
        os.environ.pop(VARIABLE, None)
        (self.root / ".verrun").mkdir(parents=True)
        (self.root / ".gitignore").write_text("target/\n.verrun/local/\n")
        (self.root / "pom.xml").write_text("<project><properties><java.version>21</java.version></properties></project>")
        for name in ("main/java/Rate", "test/java/RateTest"):
            source = self.root / f"src/{name}.java"
            source.parent.mkdir(parents=True)
            source.write_text(f"class {source.stem} {{}}\n")

        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

        git("init", "-q")
        git("add", ".")
        self.assertTrue(initialize.offer_checks(self.root, None, lambda _: None, accept=True))
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial")
        cfg = load_config(self.root / ".verrun/verrun.toml")
        self.key, _ = register(self.root, cfg, "Calculate totals", "bug", "P1", [])
        self.enterContext(patch.object(app.IsolatedExecution, "available", return_value=True))
        self.enterContext(patch.dict(build_execution._BACKENDS, {sys.platform: sys.executable}))
        self.enterContext(patch.object(app, "terminal_answer", side_effect=AssertionError("unexpected prompt")))
        self.enterContext(patch.object(quality, "java_runtimes", side_effect=AssertionError("host JDK")))
        self.enterContext(patch.object(app.Providers, "ready"))
        self.model = self.enterContext(patch.object(app.Providers, "invoke", side_effect=Blocked("fake refiner")))
        self.runner = self.enterContext(patch.object(quality, "run_process", side_effect=self.process))
        self.host = self.enterContext(patch.object(precheck.readiness, "read", return_value=("current", {"passed": True})))
        self.missing = False

    def install(self):
        os.environ[VARIABLE] = str(self.tools)
        for name in ("jdk-21/bin/java", "jdk-21/bin/javac", "maven/bin/mvn"):
            launcher = self.tools / name
            launcher.parent.mkdir(parents=True, exist_ok=True)
            launcher.touch(mode=0o700)
        (self.tools / "jdk-21/release").write_text('JAVA_VERSION="21.0.7"\n')
        (self.tools / "repository").mkdir()
        (self.tools / "repository/lib.jar").write_bytes(b"fake")

    def process(self, argv, cwd, *, label, env, **kwargs):
        self.assertFalse(self.model.called)
        if label == "jdk-version":
            return ProcessResult(argv, 0, 0, "", 'openjdk version "21.0.7"')
        if label == "mvn-version":
            return ProcessResult(argv, 0, 0, "Apache Maven 3.9.9", "")
        self.assertEqual(label, "MAVEN")
        self.assertNotEqual(cwd, self.root)
        self.assertEqual((Path(env["MAVEN_REPO_LOCAL"]) / "lib.jar").read_bytes(), b"fake")
        if self.missing:
            return ProcessResult(argv, 1, 0, "[ERROR] Could not resolve dependencies in offline mode", "")
        report = cwd / "target/surefire-reports/TEST-RateTest.xml"
        report.parent.mkdir(parents=True)
        report.write_text('<testsuite name="RateTest" tests="1" failures="0" errors="0" skipped="0">'
                          '<testcase classname="RateTest" name="one"/></testsuite>')
        return ProcessResult(argv, 0, 0, "", "")

    def cli(self, *flags):
        args = ["run-all", "--isolated", "--subscription-only", "--authorize-claude", *flags]
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = app.main(args, self.root)
        return code, out.getvalue() + err.getvalue()

    def preview(self):
        code, output = self.cli("--dry-run", "--json")
        self.assertEqual(code, 0, output)
        self.runner.assert_not_called()
        self.model.assert_not_called()
        return json.loads(output)

    def test_config_requires_a_terminal_and_applies_to_preview_and_dispatch(self):
        self.install()
        del os.environ[VARIABLE]
        home = self.root.parent / "home"
        home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), "JAVA_HOME": str(self.tools / "jdk-21"),
                                                 "MAVEN_HOME": str(self.tools / "maven")}))
        cache = self.local / "cache/consumers"
        cache.mkdir(parents=True)
        jar = cache / "lib.jar"
        jar.write_bytes(b"fake")
        with redirect_stdout(StringIO()), patch.object(app, "at_terminal", return_value=False):
            self.assertEqual(app.main(["config", "sandbox"], self.root), 1)
        self.assertFalse(self.preview()["execution_ready"])
        with redirect_stdout(StringIO()), patch.object(app, "at_terminal", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=["", "y", "yes"]):
            self.assertEqual(app.main(["config", "sandbox"], self.root), 1)
            self.assertFalse(self.preview()["execution_ready"])
            self.assertEqual(app.main(["config", "sandbox"], self.root), 0)
            self.assertTrue(self.preview()["execution_ready"])
            jar.write_bytes(b"changed")
            self.assertFalse(self.preview()["execution_ready"])
            with self.assertRaisesRegex(Blocked, "Offline inputs changed"):
                self.cli()
            self.assertEqual(app.main(["config", "sandbox", "off"], self.root), 0)
        self.runner.assert_not_called()
        self.model.assert_not_called()

    def test_missing_tools_block_preview_and_dispatch(self):
        # An absent profile needs an empty, canonical home even under a macOS /var scratch path.
        home = self.root.parent / "home"
        home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"HOME": str(home)}))
        preview = self.preview()
        self.assertFalse(preview["execution_ready"])
        self.assertIn("isolated_host_jdk_unsupported", preview["execution_blockers"])
        self.assertIn(VARIABLE, preview["isolated_java_problem"])
        with self.assertRaisesRegex(Blocked, VARIABLE):
            self.cli()
        self.runner.assert_not_called()
        self.model.assert_not_called()

    def test_macos_gradle_blocks_preview_and_dispatch_before_the_first_call(self):
        self.install()
        (self.root / "build.gradle.kts").write_text("plugins { java }\n")
        wrapper = self.root / "gradlew"
        wrapper.write_text("#!/bin/sh\nexit 1\n")
        wrapper.chmod(0o700)
        config = self.root / ".verrun/verrun.toml"
        header, original = config.read_text().split("[quality]\n")
        classification = original[original.index("[classification]"):]
        for launcher, java in ((["gradle"], True), (["./gradlew"], True), (["sh", "gradlew"], True),
                               (["gradle"], False)):
            with self.subTest(launcher=launcher, java=java), patch.object(sys, "platform", "darwin"):
                args = [*launcher, "--no-daemon", "--console=plain"]
                version = "java = 21" if java else ""
                config.write_text(header + f"""[quality]
diff = ["git", "diff", "--check"]
build_directories = ["build", ".gradle"]
cache_env = "GRADLE_USER_HOME"

[quality.red]
selector_kind = "jvm_class"
argv = {json.dumps([*args, "test", "--tests", "{suite}"])}
reports = "build/test-results/test/TEST-*.xml"
{version}

[[quality.checks]]
name = "GRADLE"
argv = {json.dumps([*args, "clean", "build"])}
reports = {{ tests = "build/test-results/test/TEST-*.xml" }}
{version}

[workspace]
files = ["build.gradle.kts", "gradlew", ".gitignore"]
prefixes = ["src/"]

""" + classification)
                subprocess.run(["git", "add", ".verrun/verrun.toml", "gradlew", "build.gradle.kts"],
                               cwd=self.root, check=True, capture_output=True)
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                "commit", "-qm", "Gradle checks"], cwd=self.root, check=True, capture_output=True)
                preview = self.preview()
                self.assertFalse(preview["execution_ready"], preview)
                self.assertIn("isolated_build_unsupported", preview["execution_blockers"])
                self.assertNotIn("isolated_host_jdk_unsupported", preview["execution_blockers"])
                with self.assertRaises(Blocked) as stopped:
                    self.cli()
                for message in (preview["isolated_java_problem"], str(stopped.exception)):
                    for word in ("Gradle", "macOS", "interactive"):
                        self.assertIn(word, message)
                self.runner.assert_not_called()
                self.model.assert_not_called()

    def test_permitted_build_precedes_refinement_and_ignores_host_readiness(self):
        self.install()
        preview = self.preview()
        self.assertTrue(preview["execution_ready"], preview)
        self.assertEqual(preview["isolated_java_note"], PREVIEW)
        code, output = self.cli()
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("fake refiner", output)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual([call.kwargs["label"] for call in self.runner.call_args_list],
                         ["jdk-version", "mvn-version", "MAVEN"])
        self.host.assert_not_called()

    def test_disappearing_cache_is_rechecked_before_any_process(self):
        self.install()
        self.assertTrue(self.preview()["execution_ready"])
        (self.tools / "repository/lib.jar").unlink()
        with self.assertRaisesRegex(Blocked, "repository"):
            self.cli()
        self.runner.assert_not_called()
        self.model.assert_not_called()

    def test_no_probe_or_build_before_permission(self):
        self.install()
        with patch.object(app.Auto, "allow_builds", return_value=False) as permission:
            self.assertEqual(self.cli()[0], app.STOPPED)
        permission.assert_called_once()
        self.runner.assert_not_called()
        self.model.assert_not_called()

    def test_offline_dependency_failure_stops_before_any_model(self):
        self.install()
        self.missing = True
        self.assertTrue(self.preview()["execution_ready"])
        code, output = self.cli()
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("Offline build failed", output)
        self.host.assert_not_called()
        self.model.assert_not_called()

    def test_interrupted_model_call_never_continues_in_the_queue(self):
        self.install()
        marker = self.local / self.key / "refine-interrupted/result.json"
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({"stage": "refine", "unfinished": True, "failure_kind": "interrupted"}))
        self.assertIn("unknown_outcome_m6", self.preview()["execution_blockers"])
        code, output = self.cli()
        self.assertEqual(code, app.STOPPED, output)
        self.assertIn("unknown outcome", output)
        self.assertIn(f"resume {self.key}", output)
        self.runner.assert_not_called()
        self.assertTrue(json.loads(marker.read_text())["unfinished"])
        self.model.assert_not_called()
