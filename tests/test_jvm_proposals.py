"""The test conventions offered at setup must match the execution contract."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import class_evidence, plugin_contract, proposal_runtime
from verrun.core import load_config
from verrun.technologies import gradle, maven


JAVA = "package demo;\nclass RateTest { @Test void price() {} }\n"
KOTLIN = "package demo\ninternal class RateTests { @Test fun price() {} }\n"
POM = "<project><modules><module>orders</module><module>payments</module></modules></project>"
FAILSAFE = """<project><build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId>
<executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals>
</execution></executions></plugin></plugins></build></project>"""
WRAPPER = {"gradlew": "", "gradle/wrapper/gradle-wrapper.jar": "",
           "gradle/wrapper/gradle-wrapper.properties": "", "build.gradle.kts": "plugins { java }"}


class JvmProposalsTest(unittest.TestCase):
    def propose(self, files, *, excluded=(), worker=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name, text in files.items():
                if not worker and name.endswith((".java", ".kt")):
                    continue
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                if name == "gradlew":
                    path.chmod(0o755)

            def read(name):
                self.assertNotIn(name, excluded)
                self.reads.append(name)
                return files[name]

            self.reads = []
            names = sorted(files.keys() - set(excluded))
            if worker:
                result = proposal_runtime.run_proposal(root, names, files.keys())
            else:
                plugin = maven if "pom.xml" in files else gradle
                result = plugin.recognise(root, names, read, "shop", set(files))
            self.assertIsInstance(result, dict, result)
            plugin_contract.proposal(result)
            path = root / "verrun.toml"
            path.write_text(result["text"])
            return load_config(path, include_local=False)["quality"]

    def test_maven_binds_each_new_class_to_its_own_module_and_surefire_report(self):
        layout = self.propose({"pom.xml": POM, "orders/pom.xml": "<project/>", "payments/pom.xml": FAILSAFE,
                               "orders/src/test/java/demo/RateTest.java": JAVA,
                               "payments/src/test/java/demo/RateTest.java": JAVA,
                               "payments/src/test/java/demo/RateIT.java": JAVA.replace("RateTest", "RateIT")},
                              worker=True)
        self.assertEqual(layout["red"]["selector_kind"], "jvm_class")
        files = [f"{module}/src/test/java/demo/FeeTest.java" for module in ("orders", "payments")]
        task = dict(kind="feature", verification="green",
                    test_files=files + ["payments/src/test/java/demo/FeeIT.java"])
        wanted = class_evidence.expected(layout["test_classes"], task, {})
        self.assertEqual({item.identity for item in wanted},
                         {("MAVEN-orders-unit", "orders", "demo.FeeTest"),
                          ("MAVEN-payments-unit", "payments", "demo.FeeTest")})

    def test_gradle_uses_ordinary_source_reader_for_kotlin_even_with_separate_build_reader(self):
        layout = self.propose({**WRAPPER, "src/test/kotlin/demo/RateTests.kt": KOTLIN,
                               "src/test/kotlin/demo/Helper.kt": "fun fixture() = 0"}, worker=True)
        self.assertEqual(layout["red"]["selector_kind"], "jvm_class")
        self.assertEqual(layout["test_classes"], [dict(root="src/test/kotlin", suffixes=["Tests.kt"],
                                                       check="GRADLE", report="tests")])

    def test_gradle_subproject_rules_only_cover_observed_endings(self):
        layout = self.propose({**WRAPPER, "settings.gradle.kts": 'include("orders")',
                               "orders/build.gradle.kts": "", "orders/src/test/java/demo/RateTest.java": JAVA,
                               "orders/src/test/java/demo/RateTests.java": JAVA.replace("RateTest", "RateTests")})
        self.assertEqual(layout["test_classes"], [dict(root="orders/src/test/java", module="orders",
                                                       suffixes=["Test.java", "Tests.java"],
                                                       check="GRADLE", report="orders")])

    def test_inconsistent_package_helper_wrong_class_or_truncated_source_prevents_guessing(self):
        for text in (KOTLIN.replace("demo", "other"), KOTLIN.replace("RateTests", "Different"),
                     KOTLIN.replace("@Test", ""), KOTLIN + "\n[... cut at 16384 bytes]",
                     KOTLIN.replace("class", "object"), KOTLIN.replace("class", "abstract class"),
                     "/*\n" + KOTLIN + "*/", KOTLIN + "class Another {}\n"):
            with self.subTest(text=text):
                layout = self.propose({"pom.xml": "<project/>", "src/test/kotlin/demo/RateTests.kt": text,
                                       "src/test/kotlin/demo/ValidTests.kt": KOTLIN.replace("Rate", "Valid"),
                                       "src/test/java/demo/RateTest.java": JAVA})
                self.assertEqual(layout["test_classes"], [dict(root="src/test/java", suffixes=["Test.java"],
                                                               check="MAVEN", report="tests")])

    def test_missing_source_or_an_overlapping_failsafe_name_never_infers_a_unit_class(self):
        for other in ("OtherTest", "ITCardTest"):
            with self.subTest(other=other):
                files = {"pom.xml": FAILSAFE, "src/test/java/demo/RateTest.java": JAVA,
                         f"src/test/java/demo/{other}.java": JAVA.replace("RateTest", other)}
                if other == "OtherTest":
                    files["src/test/java/demo/OtherTest.java"] = None
                layout = self.propose(files)
                self.assertFalse(layout.get("test_classes"))

    def test_excluded_test_is_never_read_or_assumed_to_follow_the_convention(self):
        secret = "src/test/java/demo/PasswordTest.java"
        layout = self.propose({"pom.xml": "<project/>", secret: JAVA,
                               "src/test/java/demo/RateTest.java": JAVA}, excluded=[secret])
        self.assertEqual(layout["red"]["selector_kind"], "jvm_class")
        self.assertFalse(layout.get("test_classes"))

    def test_large_root_still_gets_selector_without_reading_an_unbounded_number_of_tests(self):
        files = {f"src/test/java/demo/Rate{i}Test.java": JAVA.replace("Rate", f"Rate{i}") for i in range(5000)}
        layout = self.propose({"pom.xml": "<project/>", **files})
        self.assertEqual(layout["red"]["selector_kind"], "jvm_class")
        self.assertLessEqual(len(self.reads), 65)
        self.assertFalse(layout.get("test_classes"))
