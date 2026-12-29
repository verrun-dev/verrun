"""The contract of the shared JVM adapter: Maven and Gradle describe a project, and the proposal is byte for byte
what each plugin wrote before the adapter existed. The projects are synthetic and no command runs."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import technologies
from verrun.technologies import _jvm_adapter, gradle, maven
from verrun.technologies._jvm_adapter import JvmProject, JvmRules, propose

HEADER = """# Shared Verrun settings for this repository. Commit this file.
# Proposed by init from the files named in its output, and accepted by a person at a terminal.
# Providers, roles and pipelines are the engine's defaults; verrun.local.toml holds personal settings.
schema_version = 2
project = "shop"
"""
JAVA = "package demo;\nclass RateTest { @Test void price() {} }\n"
KOTLIN = "package demo\ninternal class RateTests { @Test fun price() {} }\n"

MAVEN_FILES = {
    "pom.xml": "<project><modules><module>orders</module><module>payments</module></modules>"
               "<properties><java.version>21</java.version></properties></project>",
    "orders/pom.xml": "<project/>", "payments/pom.xml": "<project/>",
    "orders/src/test/kotlin/demo/RateTests.kt": KOTLIN,
    "orders/src/main/resources/application.properties": "name=shop\n",
    "README.md": "# shop\n",
}
MAVEN_TEXT = HEADER + """
[quality]
diff = ["git", "diff", "--check"]
modules = ["orders", "payments"]
build_directories = ["target"]
cache_env = "MAVEN_REPO_LOCAL"

[quality.red]
selector_kind = "jvm_class"
argv = ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false", "-pl", "{module}", "-am", "-Dsurefire.failIfNoSpecifiedTests=false", "clean", "test", "-Dtest={class}"]
reports = "{module}/target/surefire-reports/TEST-*.xml"
java = 21
uses = ["maven"]
failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]
output = ["BUILD FAILURE", "There are test failures"]
suite = "the fully qualified test class, package.ClassName"
assertion = "a kotlin.test or JUnit assertion"
example = 'assertEquals(0, count, "{marker} reason")'

[[quality.checks]]
name = "MAVEN"
argv = ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false", "clean", "verify"]
java = 21
uses = ["maven"]
reports = { "orders" = "orders/target/surefire-reports/TEST-*.xml" }

[[quality.test_classes]]
root = "orders/src/test/kotlin"
module = "orders"
suffixes = ["Tests.kt"]
check = "MAVEN"
report = "orders"

[workspace]
files = ["pom.xml", "README.md"]
prefixes = ["orders/", "payments/"]

[classification]
source_extensions = [".kt", ".properties"]
production_directories = ["*/src/main"]
test_directories = ["*/src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
"""
MAVEN_EVIDENCE = [
    "pom.xml at the top of the repository: a Maven project with the modules orders, payments",
    "1 Kotlin test file under src/test, such as orders/src/test/kotlin/demo/RateTests.kt"
    ". Review test_classes (1/1 naming patterns confirmed)",
    "<java.version>21</java.version> in pom.xml: the checks run on JDK 21",
    "Surefire writes the JUnit XML reports to target/, which Git must ignore",
    "Kotlin sources under src: the commands carry -Dkotlin.compiler.daemon=false, since the Kotlin "
    "compiler daemon outlives the build and a check that leaves a process behind is stopped",
    "no test files under src/test in payments: they write no report, so reports "
    "names none of them; a module needs a line under reports once it gets its first test",
    "resource files (.properties) in orders/src/main/resources/: source_extensions names them "
    "so that a task can change those files",
]

GRADLE_FILES = {
    "gradlew": "", "gradle/wrapper/gradle-wrapper.jar": "", "gradle/wrapper/gradle-wrapper.properties": "",
    "settings.gradle.kts": 'rootProject.name = "shop"\n',
    "build.gradle.kts": "plugins { java }\njava { toolchain { languageVersion.set(JavaLanguageVersion.of(21)) } }\n",
    "src/test/java/demo/RateTest.java": JAVA,
    ".gitignore": "build/\n",
}
GRADLE_TEXT = HEADER + """
[quality]
diff = ["git", "diff", "--check"]
build_directories = ["build", ".gradle"]
cache_env = "GRADLE_USER_HOME"

[quality.red]
selector_kind = "jvm_class"
argv = ["./gradlew", "--no-daemon", "--console=plain", "--no-build-cache", "test", "--tests", "{suite}"]
reports = "build/test-results/test/TEST-*.xml"
java = 21
failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]
suite = "the fully qualified test class, package.ClassName"
assertion = "a JUnit assertion"
example = 'assertEquals(0, count, "{marker} reason")'

[[quality.checks]]
name = "GRADLE"
argv = ["./gradlew", "--no-daemon", "--console=plain", "--no-build-cache", "clean", "build"]
java = 21
reports = { tests = "build/test-results/test/TEST-*.xml" }

[[quality.test_classes]]
root = "src/test/java"
suffixes = ["Test.java"]
check = "GRADLE"
report = "tests"

[workspace]
files = ["settings.gradle.kts", "build.gradle.kts", "gradlew", ".gitignore"]
prefixes = ["gradle/", "src/"]

[classification]
source_extensions = [".java"]
production_directories = ["src/main"]
test_directories = ["src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
"""
GRADLE_EVIDENCE = [
    "settings.gradle.kts and the Gradle wrapper at the top of the repository: a Gradle project with one project",
    "1 Java test file under src/test, such as src/test/java/demo/RateTest.java"
    ". Review test_classes (1/1 naming patterns confirmed)",
    "a Java 21 toolchain in build.gradle.kts: the checks run on JDK 21",
    "Gradle writes one JUnit XML report per test class to build/test-results/test/, which Git must ignore",
    "the checks get a Gradle home of their own (GRADLE_USER_HOME), so your personal gradle.properties and "
    "init scripts stay out; the first run downloads Gradle and the dependencies again",
    "the checks run in a copy that holds the files of [workspace] only: a file the build reads from "
    "another place, such as config/, must be added there",
]


class JvmAdapterContractTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def recognise(self, plugin, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if name == "gradlew":
                path.chmod(0o755)
        return plugin.recognise(self.root, sorted(files), files.__getitem__, "shop", set(files))

    def test_maven_reactor_proposal_is_unchanged(self):
        found = self.recognise(maven, MAVEN_FILES)
        self.assertEqual(found, {"shape": "a Maven project", "text": MAVEN_TEXT, "evidence": MAVEN_EVIDENCE,
                                 "commands": ["mvn -B -ntp -Dkotlin.compiler.daemon=false clean verify"]})
        self.assertEqual(list(found), ["shape", "text", "evidence", "commands"])

    def test_gradle_wrapper_proposal_is_unchanged(self):
        found = self.recognise(gradle, GRADLE_FILES)
        self.assertEqual(found, {"shape": "a Gradle project", "text": GRADLE_TEXT, "evidence": GRADLE_EVIDENCE,
                                 "commands": ["./gradlew --no-daemon --console=plain --no-build-cache clean build"]})
        self.assertEqual(list(found), ["shape", "text", "evidence", "commands"])

    def test_refusals_stay_with_the_plugins(self):
        self.assertEqual(self.recognise(maven, {"pom.xml": "<project/>"}),
                         "it has a pom.xml and no Kotlin or Java tests under src/test")
        without_tests = {name: text for name, text in GRADLE_FILES.items() if not name.endswith(".java")}
        self.assertEqual(self.recognise(gradle, without_tests),
                         "it has a Gradle build and no Kotlin or Java tests under src/test")

    def test_named_reports_replace_the_module_reports_and_bind_the_class_rules(self):
        seen = {}

        def class_rules(tests, inventory, read, check, units):
            seen.update(check=check, units=units)
            return ["# class rules"], ". note"

        rules = JvmRules({".java": "Java"}, {".java": ("an assertion", "fail()")},
                         lambda names, bases: ([".xml"], "said"), class_rules,
                         lambda bases, inventory, names, read: (["# migrations"], ["migrated"]))
        test = "api/src/test/java/demo/ATest.java"
        reports = {"api-unit": "api/out/TEST-*.xml", "api-integration": "api/it/TEST-*.xml"}
        found = propose(JvmProject(
            tool="Ant", root=self.root, name="shop", names=(), inventory=(), read=None, modules=("api",),
            sources=([test], [".java"], ["api"]), build_files=("build.xml",), build_directories=("out",),
            cache_env="ANT_HOME", red=["ant", "test"], verify=["ant", "verify"], report="out/TEST-*.xml",
            reports=reports, summary="first", evidence=["second"], closing_evidence=["last"]), rules)
        self.assertEqual(seen, {"check": "ANT", "units": {"api": "api-unit"}})
        data = tomllib.loads(found["text"])
        self.assertEqual(data["quality"]["checks"], [{"name": "ANT", "argv": ["ant", "verify"], "reports": reports}])
        self.assertEqual(data["quality"]["red"], {
            "selector_kind": "jvm_class", "argv": ["ant", "test"], "reports": "{module}/out/TEST-*.xml",
            "failure_types": ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"],
            "suite": "the fully qualified test class, package.ClassName", "assertion": "an assertion",
            "example": "fail()"})
        self.assertEqual(data["workspace"], {"files": [], "prefixes": ["api/"]})
        self.assertEqual(data["classification"]["source_extensions"], [".java", ".xml"])
        self.assertIn("# class rules\n# migrations\n[workspace]\n", found["text"])
        self.assertEqual(found["evidence"], ["first", f"1 Java test file under src/test, such as {test}. note",
                                             "second", "migrated", "said", "last"])
        self.assertEqual((found["shape"], found["commands"]), ("a Ant project", ["ant verify"]))

    def test_the_adapter_is_a_helper_that_imports_no_other_helper(self):
        technologies.check_source(Path(_jvm_adapter.__file__))
        self.assertFalse(hasattr(_jvm_adapter, "recognise"))


if __name__ == "__main__":
    unittest.main()
