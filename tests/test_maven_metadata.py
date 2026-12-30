"""The POM is data. Only project declarations select modules and the JDK."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.technologies import maven


class MavenMetadataTest(unittest.TestCase):
    def propose(self, pom, *, module='api', link=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            if link is None:
                (root / module).mkdir()
                (root / module / "pom.xml").write_text("<project/>")
            else:
                (root / module).symlink_to(link, target_is_directory=True)
            names = ["pom.xml", f"{module}/pom.xml", f"{module}/src/test/kotlin/ApiTest.kt", "src/test/java/MainTest.java"]
            return maven.recognise(root, names, lambda name: pom if name == "pom.xml" else (root / name).read_text(), "shop", names)

    def test_real_modules_and_version_survive_commented_examples(self):
        for namespace in ("", ' xmlns="http://maven.apache.org/POM/4.0.0"'):
            with self.subTest(namespace=namespace):
                proposal = self.propose(f"""<project{namespace}>
                    <!-- <java.version>11</java.version>
                         <modules><module>old</module></modules> -->
                    <description><![CDATA[<module>example</module>]]></description>
                    <properties><java.version>21</java.version></properties>
                    <modules><module>api</module></modules></project>""")
                self.assertIsInstance(proposal, dict)
                cfg = tomllib.loads(proposal["text"])["quality"]
                self.assertEqual(cfg["modules"], ["api"])
                self.assertEqual(cfg["red"]["java"], 21)
                self.assertEqual(cfg["checks"][0]["java"], 21)
                self.assertEqual(set(cfg["checks"][0]["reports"]), {"api"})

    def test_only_active_project_properties_set_java(self):
        result = self.propose("""<project><properties><!-- <java.version>11</java.version> -->
            <maven.compiler.release>17</maven.compiler.release></properties>
            <build><plugins><plugin><configuration><java.version>22</java.version>
            </configuration></plugin></plugins></build></project>""")
        self.assertEqual(tomllib.loads(result["text"])["quality"]["red"]["java"], 17)

    def test_unusable_or_ambiguous_metadata_does_not_silently_drop_modules(self):
        for pom in ("<project><!-- unclosed", "<!DOCTYPE project><project/>",
                    "<project><modules><module>..</module></modules></project>",
                    "<project><modules><module>api</module><module>api</module></modules></project>",
                    "<project><profiles><profile><modules><module>api</module></modules></profile></profiles></project>"):
            with self.subTest(pom=pom):
                self.assertIsInstance(self.propose(pom), str)

    def test_module_paths_cannot_redirect_the_probe_or_change_the_selector(self):
        template = "<project><modules><module>{}</module></modules></project>"
        for name in ("-DskipTests", "api,other", "!excluded", "group:artifact"):
            with self.subTest(name=name):
                self.assertIsInstance(self.propose(template.format(name), module=name), str)
        with tempfile.TemporaryDirectory() as outside:
            (Path(outside) / "pom.xml").write_text("<project/>")
            self.assertIsInstance(self.propose(template.format("api"), link=outside), str)

    def test_compiler_release_wins_over_a_generic_version_hint(self):
        result = self.propose('''<project><properties><java.version>17</java.version>
            <maven.compiler.release>21</maven.compiler.release></properties></project>''')
        self.assertEqual(tomllib.loads(result["text"])["quality"]["red"]["java"], 21)

    def test_discovery_does_not_request_reports_from_a_commented_module_still_on_disk(self):
        from verrun.proposal_runtime import run_proposals

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            files = {
                "pom.xml": """<project><modules><!-- <module>old</module> --><module>api</module></modules>
                    <profiles><profile><properties><java.version>11</java.version></properties></profile></profiles>
                    </project>""",
                "api/pom.xml": "<project/>", "api/src/test/java/ApiTest.java": "",
                "old/pom.xml": "<project/>", "old/src/test/java/OldTest.java": "",
            }
            for name, text in files.items():
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                (root / name).write_text(text)
            found = run_proposals(root, sorted(files), sorted(files))
            self.assertIsInstance(found, list)
            cfg = tomllib.loads(found[0]["text"])["quality"]
            self.assertEqual(cfg["modules"], ["api"])
            self.assertEqual(cfg["checks"][0]["reports"], {"api": "api/target/surefire-reports/TEST-*.xml"})
            self.assertNotIn("java", cfg["red"])

    def test_linked_module_descriptor_is_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "api").mkdir()
            (root / "real.xml").write_text("<project/>")
            (root / "api/pom.xml").symlink_to(root / "real.xml")
            pom = "<project><modules><module>api</module></modules></project>"
            names = ["pom.xml", "api/pom.xml", "api/src/test/java/ApiTest.java"]
            self.assertIsInstance(maven.recognise(root, names, lambda name: pom, "shop", names), str)

    def test_declined_reactors_cannot_hide_test_reports(self):
        from verrun.proposal_runtime import run_proposals

        parent = "<project><modules><module>core</module><module>services</module></modules></project>"
        for child, test, missing in (
            ("<project><modules><module>billing</module></modules></project>", "billing/src/test/java/T.java", False),
            ("<project/>", "billing/src/test/kotlin/T.kt", False),
            ("<project/>", "src/it/java/ServiceIT.java", False),
            ("<project/>", "src/test/java/T.java", True),
            ("<!DOCTYPE project><project/>", "src/test/java/T.java", False),
            ("<project>" + " " * 131_073 + "</project>", "src/test/java/T.java", False),
        ):
            with self.subTest(test=test, missing=missing, size=len(child)), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                files = {"pom.xml": parent, "core/pom.xml": "<project/>", "core/src/test/java/T.java": "",
                         "services/pom.xml": child, "services/" + test: ""}
                if test.startswith("billing/"):
                    files["services/billing/pom.xml"] = "<project/>"
                for name, text in files.items():
                    (root / name).parent.mkdir(exist_ok=True, parents=True)
                    (root / name).write_text(text)
                if missing:
                    del files["services/pom.xml"]
                result = run_proposals(root, sorted(files), sorted(files))
                self.assertIsInstance(result, str)
                self.assertRegex(result, r"pom.xml|Maven")

    def test_single_module_integration_tests_need_explicit_reports(self):
        names = ["pom.xml", "src/test/java/UnitTest.java", "src/it/java/ApiIT.java"]
        self.assertIsInstance(maven.recognise(Path("."), names, lambda _: "<project/>", "app", names), str)

    def test_failsafe_bindings_require_manual_reports(self):
        plugin = """<plugin><groupId>org.apache.maven.plugins</groupId>
            <artifactId>maven-failsafe-plugin</artifactId><executions><execution>
            <goals><goal>integration-test</goal><goal>verify</goal></goals>
            </execution></executions></plugin>"""
        for child in (False, True):
            for namespace in ("", ' xmlns="http://maven.apache.org/POM/4.0.0"'):
                with self.subTest(child=child, namespace=namespace), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    binding = f"<project{namespace}><build><plugins>{plugin}</plugins></build></project>"
                    files = ({"pom.xml": "<project><modules><module>api</module></modules></project>",
                              "api/pom.xml": binding, "api/src/test/java/BillingIT.java": ""}
                             if child else {"pom.xml": binding, "src/test/java/BillingIT.java": ""})
                    for name, content in files.items():
                        (root / name).parent.mkdir(parents=True, exist_ok=True)
                        (root / name).write_text(content)
                    result = maven.recognise(root, sorted(files), lambda name: (root / name).read_text(),
                                             "app", sorted(files))
                    self.assertIsInstance(result, str)
                    self.assertRegex(result, r"(?i)failsafe.*manual.*report configuration")

    def test_parent_can_supply_failsafe_executions_but_no_report_path_is_assumed(self):
        from verrun.verification_coverage import integration_requirements, repository

        parent = """<parent><groupId>org.springframework.boot</groupId>
                    <artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent>"""
        plugin = "<plugin><artifactId>maven-failsafe-plugin</artifactId></plugin>"
        for base in ("", parent):
            with self.subTest(parent=base):
                pom = f"<project>{base}<build><plugins>{plugin}</plugins></build></project>"
                result = self.propose(pom)
                self.assertIn("Failsafe", " ".join(result["evidence"]))
                quality = tomllib.loads(result["text"])["quality"]
                found = repository(Path("."), {"pom.xml"}, read=lambda _: pom)
                self.assertTrue(any("Failsafe" in signal for signal in found.signals))
                self.assertEqual(found.required, {})
                self.assertEqual(integration_requirements(found, quality), bool(base))
                if base:
                    self.assertIn("integration_reports", found.problem)
                    quality["checks"][0]["reports"]["integration"] = "target/failsafe-reports/TEST-*.xml"
                    found = repository(Path("."), {"pom.xml"}, read=lambda _: pom)
                    self.assertTrue(integration_requirements(found, quality))
                    self.assertIsNone(found.setup_problem(quality["checks"]))

    def test_failsafe_examples_do_not_disable_surefire_proposals(self):
        plugin = """<plugin><artifactId>maven-failsafe-plugin</artifactId>
            <executions><execution><goals><goal>integration-test</goal><goal>verify</goal>
            </goals></execution></executions></plugin>"""
        pom = f"""<project><dependencies><dependency><artifactId>maven-failsafe-plugin</artifactId>
            </dependency></dependencies><build><!-- <plugins>{plugin}</plugins> -->
            <pluginManagement><plugins>{plugin}</plugins></pluginManagement></build></project>"""
        result = self.propose(pom)
        cfg = tomllib.loads(result["text"])["quality"]
        self.assertEqual(cfg["red"]["reports"], "target/surefire-reports/TEST-*.xml")

    def test_only_standard_failsafe_goals_in_build_plugins_bind(self):
        template = """<m:project xmlns:m="http://maven.apache.org/POM/4.0.0">
            <m:build><m:plugins><m:plugin><m:groupId>{group}</m:groupId>
            <m:artifactId>maven-failsafe-plugin</m:artifactId><m:executions><m:execution>
            <m:goals><m:goal>{goal}</m:goal></m:goals></m:execution></m:executions>
            </m:plugin></m:plugins></m:build></m:project>"""
        self.assertIsInstance(self.propose(template.format(group="org.apache.maven.plugins", goal="verify")), str)
        for group, goal in (("example", "verify"), ("org.apache.maven.plugins", "help")):
            with self.subTest(group=group, goal=goal):
                self.assertIsInstance(self.propose(template.format(group=group, goal=goal)), dict)

    def test_literal_managed_failsafe_needs_activation_and_both_reports(self):
        from verrun.verification_coverage import repository
        coordinates = "<groupId>shop</groupId><artifactId>root</artifactId><version>1</version>"
        plugin = "<artifactId>maven-failsafe-plugin</artifactId>"
        managed = f"""<plugin>{plugin}<version>3.2.5</version>
            <configuration><forkCount>0</forkCount><failIfNoTests>true</failIfNoTests></configuration>
            <executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals>
            </execution></executions></plugin>"""
        parent = f"""<project>{coordinates}<packaging>pom</packaging>
            <modules><module>api</module><module>other</module></modules>
            <build><pluginManagement><plugins>{managed}</plugins></pluginManagement></build></project>"""
        child = f"""<project><parent>{coordinates}</parent><artifactId>api</artifactId>
            <build><plugins><plugin>{plugin}</plugin></plugins></build></project>"""
        files = {"pom.xml": parent, "api/pom.xml": child,
                 "other/pom.xml": f"<project><parent>{coordinates}</parent><artifactId>other</artifactId></project>",
                 "other/src/test/java/OtherTest.java": "", "api/src/test/java/ApiTest.java": "",
                 "api/src/test/java/ApiIT.java": ""}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, content in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(content)
            proposal = maven.recognise(root, sorted(files), files.__getitem__, "shop", sorted(files))
            self.assertIsInstance(proposal, dict, proposal)
            checks = tomllib.loads(proposal["text"])["quality"]["checks"]
            coverage = repository(root, files, read=files.__getitem__)
            self.assertEqual(set(coverage.required.values()), {
                "api/target/surefire-reports/TEST-*.xml", "api/target/failsafe-reports/TEST-*.xml",
                "other/target/surefire-reports/TEST-*.xml"})
            self.assertIsNone(coverage.setup_problem(checks))
            del checks[0]["reports"]["api-integration"]
            self.assertIn("api/target/failsafe-reports", coverage.setup_problem(checks))
            for parent_change, child_change in (
                ("<profiles><profile/></profiles>", ""),
                ("<parent>" + coordinates + "</parent>", ""),
                ("<properties><skipITs>true</skipITs></properties>", ""),
                ("", "<properties><maven.test.skip>true</maven.test.skip></properties>"),
                ("", "<profiles><profile/></profiles>"),
            ):
                files["pom.xml"] = parent.replace("</project>", parent_change + "</project>")
                files["api/pom.xml"] = child.replace("</project>", child_change + "</project>")
                with self.subTest(parent_change=parent_change, child_change=child_change):
                    self.assertRaisesRegex(ValueError, "manual report configuration", maven.maven_layout,
                                           set(files), files.__getitem__)
            files["api/pom.xml"] = child
            for old, new in (("<goal>verify</goal>", ""), ("3.2.5", "${version}"),
                             ("<execution>", "<execution><inherited>false</inherited>"),
                             ("<configuration>", "<configuration><reportsDirectory>custom</reportsDirectory>"),
                             ("<plugin>", "<plugin><inherited>false</inherited>"),
                             ("<configuration>", "<configuration><skipITs>true</skipITs>"),
                             ("<configuration>", "<configuration><skipTests>true</skipTests>"),
                             ("<goal>verify", "<goal>verify</goal><goal>verify")):
                with self.subTest(old=old, new=new):
                    files["pom.xml"] = parent.replace(old, new)
                    self.assertRaisesRegex(ValueError, "manual report configuration", maven.maven_layout,
                                           set(files), files.__getitem__)
            files["pom.xml"] = parent
            for override in ("<version>3.5.0</version>", "<configuration><skipITs>true</skipITs></configuration>",
                             "<executions/>", plugin):
                with self.subTest(override=override):
                    files["api/pom.xml"] = child.replace("</plugin>", override + "</plugin>")
                    self.assertRaisesRegex(ValueError, "manual report configuration", maven.maven_layout,
                                           set(files), files.__getitem__)
