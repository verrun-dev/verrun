"""init proposes the resource extensions it finds under src/main/resources of a Maven or Gradle project.

A task can then name application.properties, a changelog or a template there as an implementation file. A
project without resource files gets the proposal of today. No test calls a model or runs a build.
"""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

from verrun.classification import file_rules
from verrun.proposal import propose

MARKER = "[F042 regression] resource extensions:"
POM = "<project><properties><java.version>21</java.version></properties>{modules}</project>\n"
MAVEN = {"pom.xml": POM.format(modules=""), "src/main/java/demo/A.java": "package demo;\nclass A {}\n",
         "src/test/java/demo/ATest.java": "package demo;\nclass ATest {}\n"}
WRAPPER = {"gradlew": "#!/bin/sh\n", "gradle/wrapper/gradle-wrapper.properties": "distributionUrl=x\n",
           "gradle/wrapper/gradle-wrapper.jar": ""}
GRADLE = {**WRAPPER, "settings.gradle.kts": "", "build.gradle.kts": "plugins { java }\n",
          "src/main/java/demo/A.java": "package demo;\nclass A {}\n",
          "src/test/java/demo/ATest.java": "package demo;\nclass ATest {}\n"}
PROPERTIES = {"src/main/resources/application.properties": "greeting=hello\n"}
TODAY = ('[classification]\nsource_extensions = [".java"]\nproduction_directories = ["src/main"]\n'
         'test_directories = ["src/test"]\ndocumentation_extensions = [".md"]\n'
         'documentation_files = ["README.md"]\ndocumentation_directories = []\n')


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


def rules(found):
    return file_rules(tomllib.loads(found["text"])["classification"])


def extensions(found):
    return tomllib.loads(found["text"])["classification"]["source_extensions"]


class ResourceExtensionsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def resource_lines(self, found, extension, folder):
        return [line for line in found["evidence"] if extension in line and folder in line]

    def assert_evidence(self, found, extension, folder):
        lines = self.resource_lines(found, extension, folder)
        self.assertEqual(len(lines), 1, f"{MARKER} one evidence line names {extension} and {folder}: {found['evidence']}")
        self.assertIn("task", lines[0], f"{MARKER} the evidence says a task can change the files")
        self.assertIn("change", lines[0], f"{MARKER} the evidence says a task can change the files")

    def test_maven_resource_file_is_writable_production(self):
        found = proposal(tree(self.folder / "shop", {**MAVEN, **PROPERTIES}))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(extensions(found), [".java", ".properties"],
                         f"{MARKER} the resource extension follows the code extension")
        self.assertTrue(rules(found).writable_production("src/main/resources/application.properties"),
                        f"{MARKER} a task can name application.properties as an implementation file")
        self.assert_evidence(found, ".properties", "src/main/resources/")

    def test_gradle_resource_file_is_writable_production(self):
        found = proposal(tree(self.folder / "shop", {**GRADLE, **PROPERTIES}))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(found["shape"], "a Gradle project")
        self.assertEqual(extensions(found), [".java", ".properties"],
                         f"{MARKER} the resource extension follows the code extension")
        self.assertTrue(rules(found).writable_production("src/main/resources/application.properties"),
                        f"{MARKER} a task can name application.properties as an implementation file")
        self.assert_evidence(found, ".properties", "src/main/resources/")

    def test_gradle_kotlin_resource_comes_after_the_code_extension(self):
        files = {**WRAPPER, "settings.gradle.kts": "", "build.gradle.kts": "plugins { kotlin(\"jvm\") }\n",
                 "src/main/kotlin/demo/A.kt": "package demo\nclass A\n",
                 "src/test/kotlin/demo/ATest.kt": "package demo\nclass ATest\n",
                 "src/main/resources/application.yml": "greeting: hello\n"}
        found = proposal(tree(self.folder / "orders", files))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(extensions(found), [".kt", ".yml"], f"{MARKER} .yml follows the Kotlin extension")
        self.assertTrue(rules(found).writable_production("src/main/resources/application.yml"),
                        f"{MARKER} a task can name application.yml as an implementation file")

    def test_properties_outside_production_folders_stay_refused(self):
        found = proposal(tree(self.folder / "shop", {**MAVEN, **PROPERTIES, "config/extra.properties": "x=1\n"}))
        self.assertIsInstance(found, dict, found)
        found_rules = rules(found)
        self.assertTrue(found_rules.writable_production("src/main/resources/application.properties"),
                        f"{MARKER} the resource file in the production folder is writable")
        self.assertFalse(found_rules.writable_production("config/extra.properties"),
                         "a .properties file outside the production folders stays refused")

    def test_multi_module_resources_are_found(self):
        modules = "<modules><module>api</module><module>core</module></modules>"
        files = {"pom.xml": POM.format(modules=modules), "api/pom.xml": "<project/>", "core/pom.xml": "<project/>",
                 "api/src/main/java/demo/Api.java": "package demo;\nclass Api {}\n",
                 "core/src/main/java/demo/Core.java": "package demo;\nclass Core {}\n",
                 "core/src/test/java/demo/CoreTest.java": "package demo;\nclass CoreTest {}\n",
                 "core/src/main/resources/application.yml": "greeting: hello\n",
                 "core/src/main/resources/db/changelog.xml": "<databaseChangeLog/>\n",
                 "core/src/main/resources/db/changes/001.xml": "<databaseChangeLog/>\n"}
        found = proposal(tree(self.folder / "multi", files))
        self.assertIsInstance(found, dict, found)
        self.assertEqual(extensions(found), [".java", ".yml", ".xml"],
                         f"{MARKER} the fixed-list order after the code extension, each once")
        self.assertTrue(rules(found).writable_production("core/src/main/resources/db/changelog.xml"),
                        f"{MARKER} a task can name a changelog of a module as an implementation file")
        self.assertEqual(len(self.resource_lines(found, ".xml", "core/src/main/resources/")), 1,
                         f"{MARKER} one evidence line names the folder of the module: {found['evidence']}")
        self.assertFalse(any("api/src/main/resources" in line for line in found["evidence"]),
                         "a module without resource files is not named")

    def test_project_without_resources_gets_todays_proposal(self):
        plain = proposal(tree(self.folder / "plain" / "shop", MAVEN))
        other = proposal(tree(self.folder / "other" / "shop", {
            **MAVEN, "src/test/resources/data.json": "{}\n", "src/main/resources/notes.md": "# notes\n"}))
        self.assertIsInstance(plain, dict, plain)
        self.assertIsInstance(other, dict, other)
        self.assertTrue(plain["text"].endswith(TODAY), plain["text"])
        self.assertEqual(len(plain["evidence"]), 4, plain["evidence"])
        self.assertFalse(any("resources" in line for line in plain["evidence"]), plain["evidence"])
        self.assertEqual(other["text"], plain["text"], "test resources and Markdown add no extension")
        self.assertEqual(other["evidence"], plain["evidence"])
        self.assertEqual(extensions(other), [".java"])
        self.assertNotIn(".md", extensions(other))
        self.assertFalse(rules(other).writable_production("src/main/resources/notes.md"))


if __name__ == "__main__":
    unittest.main()
