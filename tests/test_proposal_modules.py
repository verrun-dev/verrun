"""init proposes a test report only for the Maven modules and Gradle projects that have tests.

A module without a .java or .kt file under its src/test writes no report, so the proposed check names none for
it. modules, prefixes and the classification still name every module. No test calls a model or runs a build.
"""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun import initialize, proposal_runtime
from verrun.proposal import propose

MARKER = "[F060 regression] Maven reports for tested modules:"
POM = "<project><properties><java.version>21</java.version></properties>{modules}</project>\n"
SUREFIRE = "target/surefire-reports/TEST-*.xml"
GRADLE_REPORTS = "build/test-results/test/TEST-*.xml"
WRAPPER = {"gradlew": "#!/bin/sh\n", "gradle/wrapper/gradle-wrapper.properties": "distributionUrl=x\n",
           "gradle/wrapper/gradle-wrapper.jar": ""}


def tree(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if name == "gradlew":
            path.chmod(0o755)
    return root


def proposal(root):
    """What init would propose: it reads no binary file and nothing in a folder named build."""
    tracked = sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())
    names = [name for name in tracked if not name.endswith(".jar") and "build" not in name.split("/")[:-1]]
    return propose(root, names, lambda name: (root / name).read_text(), tracked)


def maven_modules(tested):
    """A Maven project with the modules api, core and web; those in tested have one test file. Without one, api is
    a pom.xml alone and the others have source and no tests."""
    modules = "<modules><module>api</module><module>core</module><module>web</module></modules>"
    files = {"pom.xml": POM.format(modules=modules)}
    for module in ("api", "core", "web"):
        name = module.capitalize()
        files[f"{module}/pom.xml"] = "<project/>"
        if module == "api" and module not in tested:
            continue
        files[f"{module}/src/main/java/demo/{name}.java"] = f"package demo;\nclass {name} {{}}\n"
        if module in tested:
            files[f"{module}/src/test/java/demo/{name}Test.java"] = f"package demo;\nclass {name}Test {{}}\n"
    return files


def settings(found):
    return tomllib.loads(found["text"])


def check_reports(found):
    return settings(found)["quality"]["checks"][0]["reports"]


def untested_lines(found, *modules):
    return [line for line in found["evidence"] if "reports" in line and all(module in line for module in modules)]


class LargeProjectTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def inventory(self, files, prefix):
        tree(self.root, files)
        paths = sorted([*files, *(f"{prefix}/{i}.txt" for i in range(5001))])
        with patch.object(initialize, "tracked", return_value=paths):
            return initialize.candidates(self.root), paths

    def test_overview_keeps_root_and_module_build_files_without_raising_the_limit(self):
        builds = {"pom.xml", "package.json", "pyproject.toml", "settings.gradle.kts", "zebra/build.gradle"}
        _, paths = self.inventory(dict.fromkeys(builds, ""), "apps")
        with patch.object(initialize, "tracked", return_value=paths):
            overview = initialize.discover(self.root)
        self.assertEqual(overview["files"], initialize.LIMITS["names"])
        self.assertEqual(set(overview["groups"]["build"]), builds)

    def test_python_and_yarn_proposals_see_sources_and_tests_beyond_the_overview(self):
        files = {"pyproject.toml": "[tool.pytest.ini_options]\n", "tests/test_app.py": "", "src/app.py": "",
                 "package.json": '{"devDependencies":{"vitest":"1"}}', "yarn.lock": "", "src/app.ts": "",
                 "tests/app.test.ts": ""}
        matches = proposal_runtime.run_proposals(self.root, *self.inventory(files, "docs"))
        self.assertIsInstance(matches, list, matches)
        self.assertEqual({settings(item)["quality"]["checks"][0]["name"] for item in matches}, {"PYTEST", "VITEST"})

    def test_late_maven_tests_are_not_mistaken_for_an_untested_module(self):
        files = maven_modules({"api", "web"})
        found = proposal_runtime.run_proposal(self.root, *self.inventory(files, "web/src/main"))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(check_reports(found), {name: f"{name}/{SUREFIRE}" for name in ("api", "web")})

    def test_late_gradle_tests_keep_their_reports_and_language(self):
        files = {**WRAPPER, "settings.gradle.kts": 'include("api", "zebra")\n',
                 "api/build.gradle": "", "api/src/test/java/AppTest.java": "",
                 "zebra/build.gradle.kts": "", "zebra/src/test/kotlin/AppTest.kt": ""}
        found = proposal_runtime.run_proposal(self.root, *self.inventory(files, "zebra/src/main"))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(check_reports(found), {name: f"{name}/{GRADLE_REPORTS}" for name in ("api", "zebra")})
        self.assertIn(".kt", settings(found)["classification"]["source_extensions"])

    def test_report_groups_include_tracked_tests_even_when_their_text_is_excluded(self):
        files = maven_modules({"api"})
        excluded = "web/src/test/java/PasswordTest.java"
        tree(self.root, files)
        found = propose(self.root, list(files), files.__getitem__, [*files, excluded])
        self.assertEqual(check_reports(found), {name: f"{name}/{SUREFIRE}" for name in ("api", "web")})
        self.assertNotIn(excluded, " ".join(found["evidence"]))

    def test_partial_module_declarations_do_not_produce_a_partial_check(self):
        files = maven_modules({"api", "web"})
        # Place the final declaration beyond the build reader's limit.
        padding = " " * proposal_runtime.BUILD_METADATA_LIMIT
        files["pom.xml"] = files["pom.xml"].replace("<module>web", padding + "<module>web")
        found = proposal_runtime.run_proposal(self.root, *self.inventory(files, "zzz"))
        self.assertIsInstance(found, str)
        self.assertIn("too long", found)


class MavenModuleReportsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def test_maven_report_only_for_modules_with_tests(self):
        found = proposal(tree(self.folder / "shop", maven_modules({"core"})))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(found["shape"], "a Maven project")
        self.assertEqual(check_reports(found), {"core": f"core/{SUREFIRE}"},
                         f"{MARKER} only the module with tests gets a report: {check_reports(found)}")
        read = settings(found)
        self.assertEqual(read["quality"]["modules"], ["api", "core", "web"], "modules names every module")
        self.assertEqual(read["workspace"]["prefixes"], ["api/", "core/", "web/"], "prefixes name every module")
        self.assertEqual(read["classification"]["production_directories"], ["*/src/main"])
        lines = untested_lines(found, "api", "web")
        self.assertEqual(len(lines), 1,
                         f"{MARKER} one evidence line names the untested modules api and web: {found['evidence']}")
        self.assertEqual(len(found["evidence"]), 5,
                         f"{MARKER} the evidence gets exactly one more line: {found['evidence']}")

    def test_maven_every_module_tested_gets_one_report_line_per_module(self):
        found = proposal(tree(self.folder / "shop", maven_modules({"api", "core", "web"})))
        self.assertIsInstance(found, dict, found)
        expected = [f'reports."{name}" = "{name}/{SUREFIRE}"' for name in ("api", "core", "web")]
        self.assertEqual([line for line in found["text"].splitlines() if line.startswith("reports.")], expected)
        self.assertEqual(len(found["evidence"]), 4, found["evidence"])
        self.assertEqual(untested_lines(found, "api", "web"), [], found["evidence"])

    def test_maven_single_module_keeps_todays_proposal(self):
        files = {"pom.xml": POM.format(modules=""), "src/main/java/demo/A.java": "package demo;\nclass A {}\n",
                 "src/test/java/demo/ATest.java": "package demo;\nclass ATest {}\n"}
        found = proposal(tree(self.folder / "shop", files))
        self.assertIsInstance(found, dict, found)
        self.assertIn(f'reports = {{ tests = "{SUREFIRE}" }}', found["text"].split("\n"), found["text"])
        self.assertEqual(len(found["evidence"]), 4, found["evidence"])

    def test_gradle_report_only_for_projects_with_tests(self):
        files = {**WRAPPER, "settings.gradle.kts": 'include("app", "lib")\n', "build.gradle.kts": "",
                 "app/build.gradle.kts": "plugins { java }\n", "lib/build.gradle.kts": "plugins { java }\n",
                 "app/src/main/java/demo/App.java": "package demo;\nclass App {}\n",
                 "app/src/test/java/demo/AppTest.java": "package demo;\nclass AppTest {}\n",
                 "lib/src/main/java/demo/Lib.java": "package demo;\nclass Lib {}\n"}
        found = proposal(tree(self.folder / "orders", files))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(found["shape"], "a Gradle project")
        self.assertEqual(check_reports(found), {"app": f"app/{GRADLE_REPORTS}"}, found["text"])
        self.assertEqual(settings(found)["quality"]["modules"], ["app", "lib"])


if __name__ == "__main__":
    unittest.main()
