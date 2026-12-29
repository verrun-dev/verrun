"""The test conventions offered at setup must match the execution contract."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import class_evidence, plugin_contract, proposal_runtime
from verrun.core import load_config
from verrun.technologies import gradle, maven


SETTINGS = "src/main/resources/application.properties"
MASTER_FILE = "src/main/resources/db/changelog/main.xml"
MASTER = '<databaseChangeLog xmlns="http://www.liquibase.org/xml/ns/dbchangelog"/>'
CHANGE_LOG = "spring.liquibase.change-log=classpath:db/changelog/main.xml\n"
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

    def test_flyway_default_location_is_per_module_and_requires_separate_integration_evidence(self):
        base = "orders/src/main/resources/"
        layout = self.propose({"pom.xml": POM, "orders/pom.xml": "<project/>", "payments/pom.xml": "<project/>",
                               "orders/src/test/java/demo/RateTest.java": JAVA,
                               base + "application.yml": "spring:\n  datasource:\n    url: ${DB_URL:jdbc:h2:mem:x}\n",
                               base + "db/migration/V1__init.sql": "SELECT 1;",
                               base + "db/migration/V2_1__rate.sql": "SELECT 2;",
                               "payments/src/main/resources/sql/V1__init.sql": "SELECT 1;"}, worker=True)
        self.assertEqual(layout.get("migrations"), [dict(tool="flyway", locations=[base + "db/migration"])])
        self.assertFalse(layout.get("integration_reports"))

    def test_gradle_flyway_default_or_literal_location(self):
        folder = "src/main/resources/db/migration"
        files = {**WRAPPER, "src/test/java/demo/RateTest.java": JAVA, folder + "/V1__init.sql": "SELECT 1;"}
        for extra in ({}, {SETTINGS: "spring.flyway.locations=classpath:db/migration\n"}):
            with self.subTest(extra=extra):
                layout = self.propose({**files, **extra}, worker=True)
                self.assertEqual(layout.get("migrations"), [dict(tool="flyway", locations=[folder])])

    def test_flyway_never_guesses_for_ambiguous_locations_or_unsupported_history(self):
        folder = "src/main/resources/db/migration/"
        script = folder + "V1__init.sql"
        files = {"pom.xml": "<project/>", "src/test/java/demo/RateTest.java": JAVA, script: "SELECT 1;"}
        for extra in ({SETTINGS: "spring.flyway.locations=classpath:db/other"},
                      {SETTINGS: "spring.flyway.enabled=false"},
                      {"src/main/resources/application-dev.yml": "name: dev"},
                      {folder + "R__rebuild.sql": "SELECT 2;"}, {folder + "invalid.sql": "SELECT 2;"}):
            with self.subTest(extra=extra):
                self.assertFalse(self.propose({**files, **extra}).get("migrations"))
        self.assertFalse(self.propose(files, excluded=[script]).get("migrations"))

    def test_reactor_uses_the_declared_master_in_the_same_module(self):
        base = "payments/src/main/resources/"
        config = ("spring:\n  application:\n    name: demo\n  liquibase:\n"
                  "    change-log: classpath:db/changelog/main.xml\n")
        layout = self.propose({"pom.xml": POM, "orders/pom.xml": "<project/>", "payments/pom.xml": FAILSAFE,
                               "orders/src/test/java/demo/RateTest.java": JAVA,
                               "payments/src/test/java/demo/RateIT.java": JAVA.replace("RateTest", "RateIT"),
                               "orders/src/main/resources/db/changelog/main.xml": "<databaseChangeLog/>",
                               base + "application.yml": config,
                               base + "db/changelog/main.xml": MASTER}, worker=True)
        self.assertEqual(layout.get("migrations"),
                         [dict(tool="liquibase", locations=[base + "db/changelog"],
                               master=base + "db/changelog/main.xml")])
        self.assertIn("payments-integration", layout["checks"][0]["reports"])

    def test_gradle_properties_propose_migration_location_without_promoting_unit_evidence(self):
        layout = self.propose({**WRAPPER, "src/test/java/demo/RateTest.java": JAVA,
                               SETTINGS: CHANGE_LOG, MASTER_FILE: MASTER}, worker=True)
        self.assertEqual(layout.get("migrations"),
                         [dict(tool="liquibase", locations=["src/main/resources/db/changelog"], master=MASTER_FILE)])
        self.assertFalse(layout.get("integration_reports"))

    def test_config_cannot_reach_other_modules_or_select_a_master_implicitly(self):
        setup = {"pom.xml": "<project/>", "src/test/java/demo/RateTest.java": JAVA, MASTER_FILE: MASTER}
        for value in ["", "# " + CHANGE_LOG, CHANGE_LOG.replace("main.xml", "other.xml"),
                      CHANGE_LOG.replace("main.xml", "../main.xml"), CHANGE_LOG.replace("main.xml", "${MASTER}"),
                      CHANGE_LOG + CHANGE_LOG, CHANGE_LOG + "spring.liquibase.enabled=false\n",
                      CHANGE_LOG + "spring.config.import=classpath:other.properties\n",
                      CHANGE_LOG + "\n[... cut at 16384 bytes]"]:
            with self.subTest(value=value):
                self.assertFalse(self.propose({**setup, SETTINGS: value}).get("migrations"))
        for extra in ("application.yaml", "application-local.properties", "config/application.yml"):
            with self.subTest(extra=extra):
                self.assertFalse(self.propose({**setup, SETTINGS: CHANGE_LOG,
                                               "src/main/resources/" + extra: ""}).get("migrations"))

    def test_unreadable_ambiguous_or_profiled_yaml_cannot_grant_a_location(self):
        config = "spring:\n  liquibase:\n    change-log: classpath:/db/changelog/main.xml\n"
        settings = "src/main/resources/application.yaml"
        setup = {"pom.xml": "<project/>", "src/test/java/demo/RateTest.java": JAVA, MASTER_FILE: MASTER}
        for value in ("example:\n  " + config.replace("\n", "\n  "), config + "---\n", config + config,
                      config + "    enabled: false\n", config + "  config:\n    activate:\n      on-profile: dev\n",
                      "spring: &s\n  liquibase: {}\n", config.replace("    change-log", "  change-log")):
            with self.subTest(value=value):
                self.assertFalse(self.propose({**setup, settings: value}).get("migrations"))
        for name in (MASTER_FILE, settings):
            with self.subTest(name=name):
                self.assertFalse(self.propose({**setup, settings: config}, excluded=[name]).get("migrations"))

    def test_xml_must_be_a_readable_liquibase_changelog(self):
        for text in ("<databaseChangeLog", "<databaseChangeLog xmlns='urn:unrelated'/>", "<project/>",
                     "<!DOCTYPE databaseChangeLog>" + MASTER, MASTER + "\n[... cut at 16384 bytes]"):
            with self.subTest(text=text):
                self.assertFalse(self.propose({"pom.xml": "<project/>", "src/test/java/demo/RateTest.java": JAVA,
                                               SETTINGS: CHANGE_LOG, MASTER_FILE: text}).get("migrations"))

    def test_large_reactor_bounds_migration_probes_and_does_not_guess_for_unread_modules(self):
        modules = [f"app{n:02}" for n in range(16)]
        files = {"pom.xml": "<project><modules>" + "".join(f"<module>{n}</module>" for n in modules)
                 + "</modules></project>", "app00/src/test/java/demo/RateTest.java": JAVA}
        for name in modules:
            files.update({name + "/pom.xml": "<project/>", name + "/" + SETTINGS: CHANGE_LOG,
                          name + "/" + MASTER_FILE: MASTER})
        layout = self.propose(files)
        self.assertEqual([item["master"] for item in layout["migrations"]],
                         [f"{name}/{MASTER_FILE}" for name in modules[:8]])
        self.assertEqual(len([name for name in self.reads if "/resources/" in name]), 16)
