"""init proposes a test report only for the Maven modules and Gradle projects that have tests.

A module without a .java or .kt file under its src/test writes no report, so the proposed check names none for
it. modules, prefixes and the classification still name every module. No test calls a model or runs a build.
"""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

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

    def test_maven_every_module_tested_keeps_todays_proposal(self):
        found = proposal(tree(self.folder / "shop", maven_modules({"api", "core", "web"})))
        self.assertIsInstance(found, dict, found)
        expected = ('reports = { "api" = "api/target/surefire-reports/TEST-*.xml", '
                    '"core" = "core/target/surefire-reports/TEST-*.xml", '
                    '"web" = "web/target/surefire-reports/TEST-*.xml" }')
        self.assertIn(expected, found["text"].split("\n"), found["text"])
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
