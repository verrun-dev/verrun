"""init proposes a runnable verrun.toml for a Maven project, a Gradle project with the wrapper and a Python
project tested with unittest.

A proposal is text and evidence. It becomes the project's settings only after a yes at a terminal, and nothing
in it is run by init. Providers are the fake codex from init_support: no test signs in or calls a model.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

import test_python_project as python_project
from verrun.core import load_config
from verrun.proposal import propose
from verrun.technologies.maven import KOTLIN_IN_PROCESS
from init_support import VERRUN, calls, converse, python_repository, tools

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
SHARED = ".verrun/verrun.toml"
STOP = ("Continue to setup now?", "n")
POM = ("<project><properties><java.version>21</java.version></properties>{modules}</project>\n")
GRADLE = Path(__file__).resolve().parent / "fixtures/gradle-project"
WRAPPER = {"gradlew": "#!/bin/sh\n", "gradle/wrapper/gradle-wrapper.properties": "distributionUrl=x\n",
           "gradle/wrapper/gradle-wrapper.jar": ""}
JAVA_TEST = "package demo;\nclass CoreTest {}\n"
TEST_CLASS = "package demo\nimport kotlin.test.Test\nclass OrderTest {{ @Test fun works() {{}} }}\n"


def tree(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if name == "gradlew":
            path.chmod(0o755)
    return root


def proposal(root, ignored=()):
    """What init would propose. It reads no binary file and nothing in a folder named build, and knows every file
    Git tracks or would track; `ignored` are files on disk that Git ignores."""
    tracked = sorted(str(path.relative_to(root)) for path in root.rglob("*")
                     if path.is_file() and ".git" not in path.parts and ".verrun" not in path.parts
                     and str(path.relative_to(root)) not in ignored)
    names = [name for name in tracked if not name.endswith(".jar") and "build" not in name.split("/")[:-1]]
    return propose(root, names, lambda name: (root / name).read_text(), tracked)


def sections(text):
    data = tomllib.loads(text)
    return {name: data[name] for name in ("quality", "workspace", "classification")}


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def loads(self, text):
        path = self.folder / "check" / "verrun.toml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        return load_config(path, include_local=False)


class ShapeTest(Folder):
    def test_missing_tests_hint_shows_both_pytest_layouts_and_unittest(self):
        hint = proposal(tree(self.folder / "calc", {"calc.py": "x = 1"}))
        self.assertIn("pytest", hint)
        self.assertIn("calc.py with test_calc.py", hint)
        self.assertIn("src/calc.py with tests/test_calc.py", hint)
        self.assertIn("unittest", hint)

    def test_python_without_discoverable_tests_is_told_what_to_add(self):
        for index, files in enumerate(({"src/calc/__init__.py": "x = 1"},
                                       {"pyproject.toml": "[project]", "src/calc.py": "x = 1"},
                                       {"calc.py": "x = 1"})):
            with self.subTest(files=list(files)):
                message = proposal(tree(self.folder / str(index), files))
                self.assertIn("tests/test_example.py", message)
                self.assertIn("unittest", message)

    def test_python_build_helper_does_not_suggest_unittest_for_other_sources(self):
        for folder in ("src", "test", "tests"):
            files = {"generate.py": "", "CMakeLists.txt": "", f"{folder}/math.cpp": ""}
            with self.subTest(folder=folder):
                self.assertEqual(proposal(tree(self.folder / folder, files)),
                                 "no installed technology recognises this project's build and tests")

    def test_python_metadata_supports_the_hint_with_non_python_assets(self):
        files = {"calc.py": "", "pyproject.toml": "[project]", "tests/input.txt": "two"}
        self.assertIn("tests/test_example.py", proposal(tree(self.folder / "assets", files)))

    def test_the_python_fixture_gets_the_settings_its_whole_task_runs_on(self):
        root = self.folder / "calc"
        shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("build", "__pycache__", ".verrun"))
        found = proposal(root)
        self.assertEqual(found["shape"], "a Python project tested with unittest")
        self.assertEqual(sections(found["text"]), sections((FIXTURE / SHARED).read_text()))
        self.assertEqual(tomllib.loads(found["text"])["project"], "calc")
        self.loads(found["text"])

    def test_a_python_project_without_src_imports_from_the_top(self):
        root = tree(self.folder / "flat", {"README.md": "# flat\n", "flat/__init__.py": "X = 1\n",
                                           "tests/test_flat.py": "import unittest\n"})
        data = self.loads(proposal(root)["text"])
        self.assertIn("--path", data["quality"]["red"]["argv"])
        self.assertEqual(data["quality"]["red"]["argv"][data["quality"]["red"]["argv"].index("--path") + 1], ".")
        self.assertEqual(data["workspace"]["prefixes"], ["flat/", "tests/"])

    def test_a_one_module_maven_project(self):
        root = tree(self.folder / "shop", {"pom.xml": POM.format(modules=""), "README.md": "# shop\n",
                                           "src/main/kotlin/demo/Order.kt": "package demo\nclass Order\n",
                                           "src/test/kotlin/demo/OrderTest.kt": TEST_CLASS.format()})
        found = proposal(root)
        self.assertEqual(found["shape"], "a Maven project")
        data = self.loads(found["text"])
        self.assertEqual(data["quality"]["red"]["argv"],
                         ["mvn", "-B", "-ntp", KOTLIN_IN_PROCESS, "clean", "test", "-Dtest={class}"])
        self.assertEqual(data["quality"]["checks"][0]["argv"],
                         ["mvn", "-B", "-ntp", KOTLIN_IN_PROCESS, "clean", "verify"])
        self.assertEqual((data["quality"]["red"]["java"], data["quality"]["checks"][0]["java"]), (21, 21))
        self.assertEqual(data["workspace"], {"files": ["pom.xml", "README.md"], "prefixes": ["src/"]})
        self.assertEqual(data["classification"]["source_extensions"], [".kt"])
        self.assertTrue(any("<java.version>21</java.version> in pom.xml" in line for line in found["evidence"]))

    def test_maven_compiles_kotlin_without_the_daemon_that_outlives_the_build(self):
        """[kotlin daemon] A check that leaves a process behind is stopped, and the Kotlin daemon stays alive."""
        kotlin_main = tree(self.folder / "main", {
            "pom.xml": POM.format(modules=""), "src/main/kotlin/demo/Order.kt": "package demo\nclass Order\n",
            "src/test/java/demo/CoreTest.java": JAVA_TEST})
        found = proposal(kotlin_main)
        data = self.loads(found["text"])
        for argv in (data["quality"]["red"]["argv"], data["quality"]["checks"][0]["argv"]):
            self.assertEqual(argv[:4], ["mvn", "-B", "-ntp", "-Dkotlin.compiler.daemon=false"],
                             "[kotlin daemon] Kotlin under src/main alone is compiled by the same plugin")
        self.assertEqual(found["commands"], ["mvn -B -ntp -Dkotlin.compiler.daemon=false clean verify"])
        self.assertEqual(sum("-Dkotlin.compiler.daemon=false" in line for line in found["evidence"]), 1,
                         "[kotlin daemon] the owner is told once why the commands carry the flag")

    def test_maven_selects_a_kotlin_module_after_the_daemon_flag(self):
        root = tree(self.folder / "parts", {
            "pom.xml": POM.format(modules="<modules><module>core</module></modules>"),
            "core/pom.xml": POM.format(modules=""),
            "core/src/main/kotlin/demo/Order.kt": "package demo\nclass Order\n",
            "core/src/test/kotlin/demo/OrderTest.kt": TEST_CLASS.format()})
        data = self.loads(proposal(root)["text"])
        self.assertEqual(data["quality"]["red"]["argv"], ["mvn", "-B", "-ntp", KOTLIN_IN_PROCESS, "-pl", "{module}",
                                                          "-am", "-Dsurefire.failIfNoSpecifiedTests=false",
                                                          "clean", "test", "-Dtest={class}"])

    def test_maven_leaves_a_java_project_its_commands(self):
        root = tree(self.folder / "plain", {"pom.xml": POM.format(modules=""),
                                            "src/main/java/demo/Core.java": "package demo;\nclass Core {}\n",
                                            "src/test/java/demo/CoreTest.java": JAVA_TEST})
        found = proposal(root)
        data = self.loads(found["text"])
        self.assertEqual(data["quality"]["red"]["argv"], ["mvn", "-B", "-ntp", "clean", "test", "-Dtest={class}"])
        self.assertEqual(data["quality"]["checks"][0]["argv"], ["mvn", "-B", "-ntp", "clean", "verify"])
        self.assertFalse([line for line in found["evidence"] if "kotlin" in line.lower()],
                         "[kotlin daemon] a project without Kotlin sources hears nothing about the daemon")

    def test_a_maven_project_with_modules_names_them(self):
        modules = "<modules><module>api</module><module>core</module></modules>"
        root = tree(self.folder / "multi", {"pom.xml": POM.format(modules=modules), "api/pom.xml": "<project/>",
                                            "core/pom.xml": "<project/>",
                                            "core/src/main/java/demo/Core.java": "package demo;\nclass Core {}\n",
                                            "core/src/test/java/demo/CoreTest.java": "package demo;\nclass CoreTest {}\n"})
        data = self.loads(proposal(root)["text"])
        self.assertEqual(data["quality"]["modules"], ["api", "core"])
        self.assertIn("{module}", data["quality"]["red"]["argv"])
        self.assertEqual(sorted(data["quality"]["checks"][0]["reports"]), ["core"])  # api has no tests
        self.assertEqual(data["workspace"]["prefixes"], ["api/", "core/"])
        self.assertEqual(data["classification"]["test_directories"], ["*/src/test"])

    def test_the_gradle_fixture_gets_the_wrapper_as_its_checks(self):
        root = self.folder / "shop"
        shutil.copytree(GRADLE, root)
        found = proposal(root)
        self.assertEqual(found["shape"], "a Gradle project")
        data = self.loads(found["text"])
        quality = data["quality"]
        wrapper = ["./gradlew", "--no-daemon", "--console=plain", "--no-build-cache"]
        self.assertEqual(quality["red"]["argv"], [*wrapper, "test", "--tests", "{suite}"])
        self.assertEqual(quality["red"]["reports"], "build/test-results/test/TEST-*.xml")
        self.assertEqual(quality["checks"][0]["argv"], [*wrapper, "clean", "build"])
        self.assertEqual(quality["checks"][0]["reports"], {"tests": "build/test-results/test/TEST-*.xml"})
        self.assertEqual((quality["red"]["java"], quality["checks"][0]["java"]), (21, 21))
        self.assertEqual((quality["build_directories"], quality["cache_env"]), (["build", ".gradle"], "GRADLE_USER_HOME"))
        for rule in (quality["red"], quality["checks"][0]):
            self.assertNotIn("uses", rule, "the wrapper is a script of the repository: no program is required on PATH")
            self.assertNotIn("output", rule, "Gradle says BUILD FAILED on standard error, where no check reads")
        self.assertNotIn("modules", quality)
        self.assertEqual(data["workspace"], {"files": ["settings.gradle.kts", "build.gradle.kts", "gradlew", "README.md",
                                                       "AGENTS.md", ".gitignore"], "prefixes": ["gradle/", "src/"]})
        self.assertEqual(data["classification"]["source_extensions"], [".java"])
        self.assertEqual((data["classification"]["production_directories"], data["classification"]["test_directories"]),
                         (["src/main"], ["src/test"]))
        self.assertEqual(found["commands"], ["./gradlew --no-daemon --console=plain --no-build-cache clean build"])
        self.assertTrue(any("a Java 21 toolchain in build.gradle.kts" in line for line in found["evidence"]))

    def test_a_gradle_project_with_projects_names_them_and_reads_reports_where_tests_are(self):
        root = tree(self.folder / "multi", {
            **WRAPPER, "settings.gradle": "rootProject.name = 'multi'\ninclude 'api', ':core' // two\n",
            "gradle.properties": "org.gradle.caching=true\n", "buildSrc/build.gradle.kts": "plugins { `kotlin-dsl` }\n",
            "api/build.gradle": "plugins { id 'java-library' }\n",
            "core/build.gradle.kts": "kotlin { jvmToolchain(17) }\n",
            "api/src/main/java/demo/Api.java": "package demo;\nclass Api {}\n",
            "core/src/main/kotlin/demo/Core.kt": "package demo\nclass Core\n",
            "core/src/test/kotlin/demo/CoreTest.kt": TEST_CLASS.format()})
        found = proposal(root)
        data = self.loads(found["text"])
        quality = data["quality"]
        self.assertEqual(quality["modules"], ["api", "core"])
        self.assertEqual(quality["red"]["argv"][4:], [":{module}:test", "--tests", "{suite}"])
        self.assertEqual(quality["red"]["reports"], "{module}/build/test-results/test/TEST-*.xml")
        self.assertEqual(quality["checks"][0]["reports"], {"core": "core/build/test-results/test/TEST-*.xml"},
                         "a project without tests has no reports, and a group of reports must have run a test")
        self.assertEqual(quality["build_directories"], ["build", ".gradle", ".kotlin"], "the Kotlin plugin writes .kotlin")
        self.assertEqual(quality["red"]["java"], 17)
        self.assertEqual(data["workspace"], {"files": ["settings.gradle", "gradle.properties", "gradlew"],
                                             "prefixes": ["gradle/", "buildSrc/", "api/", "core/"]})
        self.assertEqual(data["classification"]["source_extensions"], [".java", ".kt"])
        self.assertEqual(data["classification"]["test_directories"], ["*/src/test"])
        self.assertIn("a kotlin.test or JUnit assertion", quality["red"]["assertion"])

    def test_the_jdk_of_the_checks_is_named_only_when_gradle_itself_starts_on_it(self):
        build = {**WRAPPER, "settings.gradle.kts": "", "src/test/java/demo/CoreTest.java": JAVA_TEST}
        for name, script, java, said in (
                ("none", "plugins { java }\n", None, "no Java toolchain written as a number in the build scripts"),
                ("by-name", "java { toolchain { languageVersion = JavaLanguageVersion.of(libs.versions.java.get()) } }\n",
                 None, "no Java toolchain written as a number"),
                ("old", "java { toolchain { languageVersion = JavaLanguageVersion.of(11) } }\n", None,
                 "a Java 11 toolchain in the build scripts: the checks run on the JDK your shell uses"),
                ("two", "kotlin { jvmToolchain(17) }\njava.toolchain.languageVersion = JavaLanguageVersion.of(21)\n",
                 None, "several Java toolchains"),
                ("commented", "// jvmToolchain(17)\n/* JavaLanguageVersion.of(21) */\nkotlin { jvmToolchain( 25 ) }\n", 25,
                 "a Java 25 toolchain in build.gradle.kts")):
            with self.subTest(name):
                found = proposal(tree(self.folder / name, {**build, "build.gradle.kts": script}))
                data = self.loads(found["text"])
                self.assertEqual(data["quality"]["red"].get("java"), java)
                self.assertEqual(data["quality"]["checks"][0].get("java"), java)
                self.assertTrue(any(said in line for line in found["evidence"]), found["evidence"])

    def test_a_gradle_project_that_cannot_be_verified_is_told_why(self):
        base = {**WRAPPER, "settings.gradle.kts": "", "build.gradle.kts": "plugins { java }\n",
                "src/test/java/demo/CoreTest.java": JAVA_TEST}
        module = {"app/build.gradle.kts": "", "app/src/test/java/demo/CoreTest.java": JAVA_TEST}
        cases = {
            "no-wrapper": ({k: v for k, v in base.items() if k != "gradlew"},
                           "without the Gradle wrapper (gradlew is missing or ignored by Git)"),
            "no-jar": ({k: v for k, v in base.items() if not k.endswith(".jar")},
                       "without the Gradle wrapper (gradle/wrapper/gradle-wrapper.jar is missing or ignored by Git)"),
            "no-properties": ({k: v for k, v in base.items() if not k.endswith(".properties")},
                              "without the Gradle wrapper (gradle/wrapper/gradle-wrapper.properties is missing"),
            "nested-folder": ({**base, "settings.gradle.kts": 'include("libs/core")\n'},
                              "nested Gradle projects (libs/core)"),
            "flat": ({**base, "settings.gradle.kts": 'includeFlat("sibling")\n'}, "moves or renames a project"),
            "renamed": ({**base, **module, "settings.gradle.kts": 'include("app")\nproject(":app").name = "web"\n'},
                        "moves or renames a project"),
            "renamed-children": ({**base, "settings.gradle.kts": 'rootProject.children.forEach { it.name = "x" }\n'},
                                 "moves or renames a project"),
            "condition-on-its-own-line": ({**base, **module, "settings.gradle.kts":
                                           'if (System.getenv("CI") == null)\n    include("app")\n'},
                                          "inside a block or after a condition"),
            "else-on-its-own-line": ({**base, **module, "settings.gradle.kts":
                                      'if (full) println("all")\nelse\n    include("app")\n'},
                                     "inside a block or after a condition"),
            "applied-script": ({**base, **module, "settings.gradle.kts":
                                'include("app")\napply(from = "gradle/more.gradle.kts")\n'}, "applies another script"),
            "applied-script-groovy": ({**base, **module, "settings.gradle.kts": None,
                                       "settings.gradle": "include 'app'\napply from: 'gradle/more.gradle'\n"},
                                      "applies another script"),
            "renamed-by-find": ({**base, **module, "settings.gradle.kts":
                                 'include("app")\nfindProject(":app")?.name = "web"\n'}, "moves or renames a project"),
            "in-a-block": ({**base, **module, "settings.gradle.kts":
                            'if (System.getenv("CI") == null) {\n    include("app")\n}\n'},
                           "inside a block or after a condition"),
            "after-a-condition": ({**base, **module, "settings.gradle.kts": None, "settings.gradle": "if (full) include 'app'\n"},
                                  "inside a block or after a condition"),
            "dangling-comma": ({**base, **module, "settings.gradle.kts": None, "settings.gradle": "include 'app',\n"},
                               "computes the projects"),
            "odd-name": ({**base, "settings.gradle.kts": 'include("_shared")\n'},
                         "its Gradle project '_shared' has a name Verrun cannot use"),
            "two-settings": ({**base, "settings.gradle": ""}, "both settings.gradle.kts and settings.gradle"),
            "two-builds": ({**base, "build.gradle": ""}, "both build.gradle.kts and build.gradle"),
            "second-groovy-build": ({**base, "tools/settings.gradle": ""}, "more than one Gradle build (tools/settings.gradle)"),
            "android-block": ({**base, "build.gradle": "android {\n    compileSdk 35\n}\n"} | {"build.gradle.kts": None},
                              "Android project"),
            "multiplatform-casing": ({**base, "build.gradle.kts": "apply<KotlinMultiplatformPluginWrapper>()\n"},
                                     "Kotlin Multiplatform"),
            "source-in-gradle-folder": ({**base, "src/main/java/demo/.gradle/Tool.java": ""},
                                        "in a folder named .gradle"),
            "kotlin-source-in-kotlin-folder": ({**base, "src/main/kotlin/A.kt": "", "src/main/kotlin/.kotlin/B.kt": ""},
                                               "in a folder named .kotlin"),
            "cut-settings": ({**base, "settings.gradle.kts": 'include("a")\n[... cut at 16384 bytes]'},
                             "its settings.gradle.kts is too long to be read whole"),
            "cut-build": ({**base, "build.gradle.kts": "plugins { java }\n[... cut at 16384 bytes]"},
                          "its build.gradle.kts is too long to be read whole"),
            "maven-refuses": ({**base, "pom.xml": POM.format(modules="<modules><module>a/b</module></modules>")},
                              "a Gradle build beside its pom.xml"),
            "build-only-no-wrapper": ({"build.gradle": "", "src/test/java/demo/CoreTest.java": JAVA_TEST},
                                      "without the Gradle wrapper"),
            "nested-project": ({**base, "settings.gradle.kts": 'include(":libs:core")\n'},
                               "nested Gradle projects (libs:core)"),
            "computed-include": ({**base, "settings.gradle.kts": 'val name = "a"\ninclude(name)\n'},
                                 "computes the projects it includes (include name)"),
            "include-in-a-loop": ({**base, "settings.gradle.kts": 'listOf("a", "b").forEach { include(it) }\n'},
                                  "inside a block or after a condition"),
            "interpolated-include": ({**base, "settings.gradle.kts": 'include("$prefix-app")\n'},
                                     "computes the projects it includes"),
            "composite": ({**base, "settings.gradle.kts": 'includeBuild("build-logic")\n'}, "composite build"),
            "moved-project": ({**base, **module, "settings.gradle.kts":
                               'include("app")\nproject(":app").projectDir = file("x")\n'},
                              "moves or renames a project"),
            "second-build": ({**base, "tools/settings.gradle.kts": ""}, "more than one Gradle build (tools/settings.gradle.kts)"),
            "missing-project": ({**base, "settings.gradle.kts": 'include("app")\n'},
                                "not folders at the top of the repository, each with a build script"),
            "multiplatform": ({**base, "build.gradle.kts": 'plugins { kotlin("multiplatform") }\n'},
                              "Kotlin Multiplatform"),
            "multiplatform-catalog": ({**base, "gradle/libs.versions.toml":
                                       '[plugins]\nkmp = { id = "org.jetbrains.kotlin.multiplatform" }\n'},
                                      "Kotlin Multiplatform"),
            "common-main": ({**base, "src/commonMain/kotlin/A.kt": ""}, "Kotlin Multiplatform"),
            "android": ({**base, "build.gradle.kts": 'plugins { id("com.android.application") }\n'}, "Android project"),
            "android-manifest": ({**base, "src/main/AndroidManifest.xml": "<manifest/>"}, "Android project"),
            "source-in-build": ({**base, "src/main/java/demo/build/Tool.java": ""},
                                "keeps src/main/java/demo/build/Tool.java in a folder named build"),
            "root-source": ({**base, **module, "settings.gradle.kts": 'include("app")\n'},
                            "root project has source of its own"),
            "groovy-tests-only": ({k: v for k, v in base.items() if not k.endswith(".java")}
                                  | {"src/test/groovy/ASpec.groovy": ""}, "no Kotlin or Java tests under src/test"),
        }
        for name, (files, reason) in cases.items():
            with self.subTest(name=name):
                found = proposal(tree(self.folder / name, {k: v for k, v in files.items() if v is not None}))
                self.assertIsInstance(found, str)
                self.assertIn(reason, found)

    def test_a_wrapper_the_checks_could_not_start_is_no_wrapper(self):
        files = {**WRAPPER, "settings.gradle.kts": "", "build.gradle.kts": "plugins { java }\n",
                 "src/test/java/demo/CoreTest.java": JAVA_TEST}
        root = tree(self.folder / "plain", files)
        (root / "gradlew").chmod(0o644)
        self.assertIn("its gradlew is not executable", proposal(root))
        root = tree(self.folder / "ignored", files)
        self.assertIn("gradle/wrapper/gradle-wrapper.jar is missing or ignored by Git",
                      proposal(root, ignored=("gradle/wrapper/gradle-wrapper.jar",)))
        self.assertIsInstance(proposal(root), dict)

    def test_the_projects_of_a_settings_script_as_people_write_them(self):
        module = lambda name: {f"{name}/build.gradle": "", f"{name}/src/test/java/demo/CoreTest.java": JAVA_TEST}
        folders = {**WRAPPER, **module("a"), **module("b"), **module("c")}
        for name, settings, modules in (
                ("groovy-continued", "include 'a',\n        'b',\n        'c'\nrootProject.name = 'x'\n", ["a", "b", "c"]),
                ("kotlin-trailing-comma", 'include(\n    "a",\n    "b",\n)\n', ["a", "b"]),
                ("twice", 'include("a")\ninclude(":a", ":b")\n', ["a", "b"]),
                ("after-a-call", 'println("x")\ninclude("a")\nif (full) { println("y") }\ninclude("b")\n', ["a", "b"]),
                ("one-by-one", "include 'a'\n\ninclude 'b'\n", ["a", "b"]),
                ("comment-with-a-pattern", '// all of libs/* are included\ninclude("a")\n/* old */\ninclude("b")\n', ["a", "b"]),
                ("texts-with-patterns", 'val g = "src/*"\ninclude("a")\nval h = "**/x"\ninclude("b")\n', ["a", "b"]),
                ("the-word-in-a-name", 'rootProject.name = "include-demo"\ninclude("c")\n', ["c"]),
                ("other-includes", 'dependencyResolutionManagement { repositories { mavenCentral { content { '
                                   'includeGroup("x") } } } }\ninclude("b")\n', ["b"])):
            with self.subTest(name):
                found = proposal(tree(self.folder / name, {**folders, "settings.gradle": settings}))
                self.assertIsInstance(found, dict, found)
                data = self.loads(found["text"])
                self.assertEqual(data["quality"]["modules"], modules)
                self.assertEqual(sorted(data["quality"]["checks"][0]["reports"]), modules)
                self.assertEqual(data["workspace"]["prefixes"], ["gradle/", *(m + "/" for m in modules)])

    def test_a_build_script_alone_is_a_project_and_its_own_settings_in_buildsrc_are_no_second_build(self):
        root = tree(self.folder / "one", {**WRAPPER, "build.gradle": "plugins { id 'java' }\n",
                                          "buildSrc/settings.gradle.kts": "", "buildSrc/build.gradle.kts": "",
                                          "src/test/resources/settings.gradle": "",
                                          "src/test/java/demo/CoreTest.java": JAVA_TEST})
        found = proposal(root)
        data = self.loads(found["text"])
        self.assertEqual(data["workspace"], {"files": ["build.gradle", "gradlew"],
                                             "prefixes": ["gradle/", "buildSrc/", "src/"]})
        self.assertTrue(found["evidence"][0].startswith("build.gradle and the Gradle wrapper"))
        self.assertEqual(data["quality"]["red"]["failure_types"],
                         ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"])

    def test_a_toolchain_between_patterns_is_read_and_one_in_a_text_or_comment_is_not(self):
        script = ('tasks.test { exclude("**/*IT.class") }\nkotlin { jvmToolchain(21) }\n'
                  'tasks.jar { exclude("**/generated/**") }\nval note = "jvmToolchain(17)" // jvmToolchain(25)\n')
        root = tree(self.folder / "patterns", {**WRAPPER, "settings.gradle.kts": "", "build.gradle.kts": script,
                                               "src/test/java/demo/CoreTest.java": JAVA_TEST})
        self.assertEqual(self.loads(proposal(root)["text"])["quality"]["red"]["java"], 21)

    def test_a_commented_out_include_and_a_url_are_read_as_what_they_are(self):
        root = tree(self.folder / "one", {
            **WRAPPER, "settings.gradle.kts": '// include("old")\n/* include("older") */\n'
                                              'pluginManagement { repositories { maven("https://example.invalid/m2") } }\n',
            "build.gradle.kts": "plugins { java }\n", "src/test/java/demo/CoreTest.java": JAVA_TEST})
        data = self.loads(proposal(root)["text"])
        self.assertNotIn("modules", data["quality"])
        self.assertEqual(data["workspace"]["prefixes"], ["gradle/", "src/"])

    def test_a_repository_that_got_a_maven_or_python_proposal_still_gets_it_beside_a_gradle_build(self):
        build = {**WRAPPER, "settings.gradle.kts": "", "build.gradle.kts": "", "src/test/java/demo/CoreTest.java": JAVA_TEST}
        root = tree(self.folder / "both", {**build, "pom.xml": POM.format(modules="")})
        self.assertEqual(proposal(root)["shape"], "a Maven project")
        root = tree(self.folder / "python", {**build, "tools/gen/__init__.py": "", "tests/test_gen.py": "import unittest\n"})
        self.assertEqual(proposal(root)["shape"], "a Python project tested with unittest")

    def test_pytest_gets_an_xunit2_proposal_with_file_selector(self):
        root = tree(self.folder / "pytest", {"src/a/__init__.py": "", "tests/test_a.py": "import pytest\n"})
        proposed = proposal(root)
        self.assertEqual(proposed["shape"], "a Python project tested with pytest")
        quality = self.loads(proposed["text"])["quality"]
        self.assertEqual(quality["red"]["selector_kind"], "file_path")
        self.assertIn("junit_family=xunit2", quality["red"]["argv"])
        self.assertIn("{test_file}", quality["red"]["argv"])

    def test_what_is_not_verified_end_to_end_gets_no_proposal_and_a_reason(self):
        cases = {
            "top": ({"a.py": "", "tests/test_a.py": "import unittest\n"}, "modules at the top of the repository"),
            "node": ({"package.json": "{}", "index.js": ""}, "no installed technology recognises"),
            "maven-no-tests": ({"pom.xml": POM.format(modules=""), "src/main/java/A.java": ""}, "no Kotlin or Java tests"),
        }
        for name, (files, reason) in cases.items():
            with self.subTest(name=name):
                found = proposal(tree(self.folder / name, files))
                self.assertIsInstance(found, str)
                self.assertIn(reason, found)


@unittest.skipUnless(shutil.which("git"), "needs git on PATH")
class InitTest(Folder):
    def setUp(self):
        super().setUp()
        self.bin = self.folder / "bin"
        self.env = tools(self.bin)
        self.repo = python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")

    def verrun(self, *argv):
        done = subprocess.run([str(VERRUN), *argv], cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def test_a_yes_at_the_terminal_writes_the_proposal_and_the_repository_can_run_tasks(self):
        code, out = converse([str(VERRUN), "init"], self.repo, self.env, [("Save these build checks?", "y"), STOP])
        self.assertEqual(code, 1, out)
        self.assertIn("this looks like a Python project tested with unittest", " ".join(out.split()))
        self.assertIn("because: 1 test file in tests/ that import unittest", out)
        self.assertIn("Git does not ignore build/ here", out)
        self.assertIn("Verrun can run complete tasks in this repository", out)
        data = load_config(self.repo / SHARED, include_local=False)
        self.assertEqual(data["quality"]["checks"][0]["name"], "UNITTEST")
        self.assertFalse((self.repo / "build").exists(), "init ran none of the commands it proposed")
        code, out = self.verrun("status")
        self.assertEqual(code, 0, out)
        self.assertIn("No tasks yet", out)
        self.assertEqual(calls(self.bin, "model"), [])

    def test_an_invalid_answer_repeats_the_build_consent_before_setup(self):
        question = "? Save these build checks? [y/N/v]:"
        code, out = converse([str(VERRUN), "init"], self.repo, {**self.env, "NO_COLOR": "1"},
                             [(question, "maybe"), (question, "yes"), STOP])
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count(question), 2)
        self.assertIn("↳ Answer y, n or v (Enter = not now).", out)
        self.assertLess(out.index("✓ Init complete"), out.index("Continue to setup now?"))
        self.assertEqual(load_config(self.repo / SHARED)["quality"]["checks"][0]["name"], "UNITTEST")
        self.assertEqual(calls(self.bin), [])

    def test_where_nobody_can_answer_the_flag_in_the_command_is_the_yes(self):
        code, out = self.verrun("init", "--accept-proposal")
        self.assertEqual(code, 0, out)
        self.assertIn("Proposed .verrun/verrun.toml, nothing written yet:", out, "shown in full before it is written")
        self.assertIn("Accepted with --accept-proposal.\n  ✓ written   .verrun/verrun.toml  ·", out)
        self.assertEqual(load_config(self.repo / SHARED, include_local=False)["quality"]["checks"][0]["name"], "UNITTEST")
        self.assertFalse((self.repo / "build").exists(), "init ran none of the commands it proposed")
        before = (self.repo / SHARED).read_text()
        code, out = self.verrun("init", "--accept-proposal")
        self.assertEqual((code, (self.repo / SHARED).read_text()), (0, before), "settings that exist are kept")
        self.assertNotIn("Accepted with", out)
        self.assertEqual(calls(self.bin, "model"), [])

    def test_a_gradle_repository_gets_its_settings_and_none_of_its_commands_run(self):
        self.repo = self.folder / "shop"
        shutil.copytree(GRADLE, self.repo, ignore=shutil.ignore_patterns(".gradle", "build"))
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        code, out = self.verrun("init", "--accept-proposal")
        self.assertEqual(code, 0, out)
        self.assertIn("this looks like a Gradle project", out)
        self.assertIn("because: settings.gradle.kts and the Gradle wrapper at the top of the repository", out)
        self.assertIn("Commands for each task in a copy of the repository\n"
                      "    ./gradlew --no-daemon --console=plain --no-build-cache clean build\n", out)
        self.assertNotIn("Git does not ignore", out, "the fixture ignores build/ and .gradle/")
        self.assertIn("Verrun can run complete tasks in this repository", out)
        data = load_config(self.repo / SHARED, include_local=False)
        self.assertEqual((data["quality"]["checks"][0]["name"], data["quality"]["cache_env"]), ("GRADLE", "GRADLE_USER_HOME"))
        self.assertFalse((self.repo / "build").exists(), "init ran none of the commands it proposed")
        self.assertEqual(calls(self.bin, "model"), [])

    def test_a_gradle_script_that_init_may_not_read_is_named_and_not_taken_as_empty(self):
        for name in ("settings.gradle.kts", "build.gradle.kts"):
            with self.subTest(name):
                self.repo = self.folder / f"secret-{name}"
                shutil.copytree(GRADLE, self.repo)
                script = self.repo / name
                script.write_text(script.read_text() + "// token: ghp_" + "a1B2" * 9 + "\n")
                subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
                code, out = self.verrun("init", "--accept-proposal")
                self.assertIn(f"its {name} could not be read", out)
                self.assertNotIn("Accepted with", out)

    def test_a_gradle_source_file_in_a_build_folder_is_seen_by_init_itself(self):
        self.repo = self.folder / "shop"
        shutil.copytree(GRADLE, self.repo)
        (self.repo / "src/main/java/demo/build").mkdir()
        (self.repo / "src/main/java/demo/build/Tool.java").write_text("package demo.build;\nclass Tool {}\n")
        (self.repo / ".gitignore").write_text(".gradle/\n/build/\n")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        code, out = self.verrun("init", "--accept-proposal")
        self.assertIn("No build and test checks are proposed for this repository: it keeps "
                      "src/main/java/demo/build/Tool.java in a folder named build", out)
        self.assertNotIn("Accepted with", out)

    def test_anything_but_yes_keeps_the_settings_for_reading_only_and_asks_again_next_time(self):
        for answer in ("", "n"):
            with self.subTest(answer=answer):
                code, out = converse([str(VERRUN), "init"], self.repo, self.env,
                                     [("Save these build checks?", answer), STOP])
                self.assertIn("Build checks left for later.", out)
                self.assertIn('build_verification = "unsupported"', (self.repo / SHARED).read_text())
        code, out = converse([str(VERRUN), "init"], self.repo, self.env, [("Save these build checks?", "yes"), STOP])
        self.assertEqual(code, 1, out)
        self.assertNotIn("build_verification", (self.repo / SHARED).read_text())

    def test_without_a_terminal_the_proposal_is_shown_and_not_accepted(self):
        code, out = self.verrun("init")
        self.assertIn("Proposed .verrun/verrun.toml, nothing written yet", out)
        self.assertIn("Not accepted: nobody can answer here", out)
        self.assertIn('build_verification = "unsupported"', (self.repo / SHARED).read_text())

    def test_settings_the_project_already_has_are_kept_and_nothing_is_proposed(self):
        own = (FIXTURE / SHARED).read_text()
        (self.repo / ".verrun").mkdir()
        (self.repo / SHARED).write_text(own)
        code, out = self.verrun("init")
        self.assertNotIn("Proposed", out)
        self.assertEqual((self.repo / SHARED).read_text(), own)

    def test_a_repository_of_another_shape_is_told_why_and_keeps_the_reading_settings(self):
        shutil.rmtree(self.repo / "tests")
        code, out = self.verrun("init")
        self.assertIn("No build and test checks are proposed for this repository: Python", out)
        self.assertIn("tests/test_example.py", out)
        self.assertIn('build_verification = "unsupported"', (self.repo / SHARED).read_text())


class ProposedSettingsFlowTest(python_project.WholeFlowTest):
    """The whole task of the Python project, on the settings init proposes for it instead of its own file."""

    def setUp(self):
        super().setUp()
        found = proposal(self.root)
        (self.root / SHARED).write_text(found["text"])
        self.git("commit", "-qam", "settings as init proposed them")


if __name__ == "__main__":
    unittest.main()
