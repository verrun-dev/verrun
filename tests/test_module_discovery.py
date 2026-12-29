"""Literal module graphs, including parent aggregation, without invoking a build."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import quality_checks
from verrun.technologies import gradle, maven

WRAPPER = {"gradlew": "", "gradle/wrapper/gradle-wrapper.jar": "", "gradle/wrapper/gradle-wrapper.properties": ""}
TEST = "package shop; class RateTest { @Test void rate() {} }"
PARENT = "<groupId>shop</groupId><artifactId>parent</artifactId><version>1</version>"
DOMAIN = "<groupId>shop</groupId><artifactId>domain</artifactId>"
MODULES = "<modules><module>domain</module><module>api</module></modules>"
MAVEN = {"pom.xml": f"<project>{PARENT}{MODULES}</project>",
         "api/pom.xml": f"<project><parent>{PARENT}</parent><artifactId>api</artifactId></project>",
         "domain/pom.xml": f"<project><parent>{PARENT}</parent><artifactId>domain</artifactId></project>",
         "api/src/test/java/shop/RateTest.java": TEST}
GRADLE = {**WRAPPER, "settings.gradle.kts": 'include("domain", "api")',
          "api/build.gradle.kts": "", "domain/build.gradle.kts": "", "api/src/test/java/shop/RateTest.java": TEST}


class ModuleDiscovery(unittest.TestCase):
    def propose(self, files):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                if name == "gradlew":
                    path.chmod(0o755)
            plugin = gradle if "gradlew" in files else maven
            result = plugin.recognise(root, sorted(files), files.__getitem__, "shop", set(files))
            return tomllib.loads(result["text"]) if isinstance(result, dict) else result

    def test_off_root_or_maven_four_layout_is_explained(self):
        self.assertRegex(self.propose({"sub/pom.xml": "<project/>"}), r"pom.xml.*root|root.*pom.xml")
        for tag in ("subprojects", "subProjects"):
            with self.subTest(tag=tag):
                pom = f"<project><{tag}><subproject>api</subproject></{tag}></project>"
                result = self.propose({"pom.xml": pom, "src/test/java/shop/RateTest.java": TEST})
                self.assertRegex(result, r"(?i)Maven 4|subprojects")

    def test_maven_duplicate_coordinates_and_dynamic_module_do_not_create_a_graph(self):
        duplicate = self.propose({**MAVEN, "api/pom.xml": MAVEN["domain/pom.xml"]})
        self.assertRegex(duplicate, r"(?i)ambiguous|duplicate")
        for path in ("../api", "a/-all", "a/../b", "a//b", "a/:b", "a/${module}", "a/b,other"):
            with self.subTest(path=path):
                self.assertIsInstance(self.propose({**MAVEN, "pom.xml": MAVEN["pom.xml"].replace("api", path)}), str)

    def test_no_guesses_for_dynamic_or_undeclared_gradle_dependencies(self):
        for edge in ('project(variable)', 'project(":${name}")', 'project(":unknown")', 'project(":../api")'):
            with self.subTest(edge=edge):
                result = self.propose({**GRADLE, "api/build.gradle.kts": "dependencies { api(" + edge + ") }"})
                self.assertRegex(result, r"(?i)project|dependenc")

    def test_duplicate_normalized_report_labels_are_rejected(self):
        files = {**WRAPPER, "settings.gradle.kts": 'include(":lib:api", "lib-api")'}
        for path in ("lib/api", "lib-api"):
            files[path + "/build.gradle.kts"] = ""
            files[path + "/src/test/java/shop/RateTest.java"] = TEST
        self.assertRegex(self.propose(files), r"(?i)ambiguous|duplicate")

    def table(self, cfg):
        self.assertIsInstance(cfg, dict, cfg)
        quality = cfg["quality"]
        quality_checks(quality)
        table = {item["path"]: item for item in quality["module_layout"]}
        self.assertEqual(set(quality["modules"]), set(table))
        reports = {r for item in table.values() for r in item["unit_reports"] + item["integration_reports"]}
        self.assertEqual(reports, set(quality["checks"][0]["reports"].values()))
        return table

    def test_maven_parent_coordinates_external_and_managed_dependencies(self):
        dependencies = f"""<dependencyManagement><dependencies><dependency>{DOMAIN}</dependency>
                           </dependencies></dependencyManagement>
            <dependencies>
              <dependency>{DOMAIN}<version>${{project.version}}</version></dependency>
              <dependency>{DOMAIN.replace("shop", "other")}</dependency>
            </dependencies>"""
        api = MAVEN["api/pom.xml"].replace("</project>", dependencies + "</project>")
        table = self.table(self.propose({**MAVEN, "api/pom.xml": api}))
        self.assertEqual(table["api"]["depends_on"], ["domain"])
        self.assertEqual(table["domain"]["depends_on"], [])
        self.assertEqual(table["api"]["unit_sources"], ["src/test"])
        self.assertEqual(table["api"]["unit_reports"], ["api/target/surefire-reports/TEST-*.xml"])

    def test_maven_aggregation_keeps_only_its_descriptor_and_declared_leaf_projects(self):
        files = {"pom.xml": MAVEN["pom.xml"].replace("api", "services"),
                 "services/pom.xml": "<project><artifactId>services</artifactId><packaging>pom</packaging>"
                                     "<modules><module>api</module></modules></project>",
                 "domain/pom.xml": MAVEN["domain/pom.xml"],
                 "services/api/pom.xml": MAVEN["api/pom.xml"].replace("</project>", f"<dependencies>"
                     f"<dependency>{DOMAIN}</dependency></dependencies></project>"),
                 "services/api/src/test/java/shop/RateTest.java": TEST}
        cfg = self.propose(files)
        table = self.table(cfg)
        self.assertEqual(table["services/api"]["depends_on"], ["domain"])
        self.assertEqual(table["services/api"]["unit_reports"],
                         ["services/api/target/surefire-reports/TEST-*.xml"])
        self.assertIn("services/pom.xml", cfg["workspace"]["files"])
        self.assertNotIn("services/", cfg["workspace"]["prefixes"])

    def test_gradle_nested_kotlin_and_groovy_project_dependencies_and_report_paths(self):
        for settings, build, include, call in (
                ("settings.gradle.kts", "build.gradle.kts", 'include(":lib:domain", ":app:api")',
                 'api(project(":lib:domain"))'),
                ("settings.gradle", "build.gradle", "include ':lib:domain', ':app:api'",
                 "implementation project(':lib:domain')")):
            with self.subTest(settings=settings):
                files = {**WRAPPER, settings: include,
                         "app/api/" + build: "dependencies { " + call + ' } // project(":never")\n',
                         "lib/domain/" + build: "println 'project(ignored)'\n",
                         "app/api/src/test/java/shop/RateTest.java": TEST}
                cfg = self.propose(files)
                table = self.table(cfg)
                self.assertEqual(table["app/api"]["depends_on"], ["lib/domain"])
                self.assertEqual(table["app/api"]["unit_reports"], ["app/api/build/test-results/test/TEST-*.xml"])
                self.assertNotIn("app/", cfg["workspace"]["prefixes"])

    def test_gradle_custom_test_task_is_tied_to_its_module(self):
        files = {**GRADLE, "api/build.gradle.kts": 'tasks.register<Test>("intTest") {}',
                 "api/src/intTest/java/shop/RateIT.java": TEST}
        row = self.table(self.propose(files))["api"]
        self.assertEqual(row["integration_sources"], ["src/intTest"])
        self.assertEqual(row["integration_reports"], ["api/build/test-results/intTest/TEST-*.xml"])

    def test_parent_cannot_claim_child_reports_or_unrelated_inputs(self):
        files = {**WRAPPER, "settings.gradle.kts": 'include("shop", ":shop:api")',
                 "shop/build.gradle.kts": "", "shop/api/build.gradle.kts": 'tasks.register<Test>("intTest") {}',
                 "shop/src/test/java/shop/RateTest.java": TEST,
                 "shop/api/src/test/java/shop/src/RateTest.java": TEST}
        cfg = self.propose(files)
        table = self.table(cfg)
        self.assertNotIn("shop/", cfg["workspace"]["prefixes"])
        self.assertIn("shop/build.gradle.kts", cfg["workspace"]["files"])
        self.assertIn("shop/src/", cfg["workspace"]["prefixes"])
        self.assertEqual(table["shop"]["integration_reports"], [])
        self.assertEqual(table["shop/api"]["integration_reports"], ["shop/api/build/test-results/intTest/TEST-*.xml"])

    def test_custom_unit_task_does_not_count_as_an_integration_test(self):
        files = {**GRADLE, "api/build.gradle.kts": 'tasks.register<Test>("unitTest") {}'}
        row = self.table(self.propose(files))["api"]
        self.assertEqual(row["integration_sources"], [])
        self.assertEqual(row["integration_reports"], [])
        self.assertIn("api/build/test-results/unitTest/TEST-*.xml", row["unit_reports"])

    def test_failsafe_shared_source_has_distinct_group_from_surefire(self):
        plugin = """<build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId>
                    <executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals>
                    </execution></executions></plugin></plugins></build>"""
        files = {**MAVEN, "api/pom.xml": MAVEN["api/pom.xml"].replace("</project>", plugin + "</project>"),
                 "api/src/test/java/shop/RateIT.java": TEST.replace("RateTest", "RateIT")}
        row = self.table(self.propose(files))["api"]
        self.assertIn("src/test", row["integration_sources"])
        self.assertEqual(row["integration_reports"], ["api/target/failsafe-reports/TEST-*.xml"])
        self.assertEqual(row["unit_reports"], ["api/target/surefire-reports/TEST-*.xml"])

    def test_nested_discovery_does_not_read_symlinked_descriptor_or_its_parent(self):
        for plugin, build, files in (
            (maven, "pom.xml", {"pom.xml": "<project><modules><module>lib/api</module></modules></project>"}),
            (gradle, "build.gradle.kts", {**WRAPPER, "settings.gradle.kts": 'include(":lib:api")'}),
        ):
            with self.subTest(tool=plugin.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "repo"
                child = "lib/api/" + build
                files[child] = "<project/>" if plugin is maven else ""
                for name, text in files.items():
                    path = root / name if name != child else Path(tmp) / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                    if name == "gradlew":
                        path.chmod(0o755)
                (root / "lib").symlink_to(Path(tmp) / "lib")

                def read(name):
                    self.assertNotEqual(name, child)
                    return files[name]

                self.assertIsInstance(plugin.recognise(root, sorted(files), read, "shop", set(files)), str)

    def test_unlisted_parent_build_script_is_not_silently_omitted(self):
        files = {**WRAPPER, "settings.gradle.kts": 'include(":shop:api")',
                 "shop/build.gradle.kts": "", "shop/api/build.gradle.kts": "",
                 "shop/api/src/test/java/shop/RateTest.java": TEST}
        self.assertRegex(self.propose(files), r"(?i)parent|explicit|declared")

    def test_nested_checks_require_the_same_reports_and_classify_only_the_declared_modules(self):
        from verrun import classification, verification_coverage

        module = "services/orders"
        path = module + "/src/test/java/shop/RateTest.java"
        shared = {path: "package shop;\nclass RateTest { @Test void rate() {} }",
                  module + "/src/main/resources/db/migration/V1__init.sql": "create table rates(id int);"}
        plugin = """<build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId>
                    <executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals>
                    </execution></executions></plugin></plugins></build>"""
        for files in (
                {**shared, "pom.xml": "<project><modules><module>services</module></modules></project>",
                 "services/pom.xml": "<project><packaging>pom</packaging><modules><module>orders</module>"
                                     "</modules></project>",
                 module + "/pom.xml": f"<project>{plugin}</project>"},
                {**shared, **WRAPPER, "settings.gradle.kts": 'include(":services:orders")',
                 module + "/build.gradle.kts": 'tasks.register<Test>("integrationTest") {}'}):
            with self.subTest(files=list(files)):
                cfg = self.propose(files)
                self.table(cfg)
                quality = cfg["quality"]
                coverage = verification_coverage.repository(None, files, read=files.__getitem__)
                verification_coverage.integration_requirements(coverage, quality)
                self.assertIsNone(coverage.setup_problem(quality["checks"]))
                self.assertEqual(quality["checks"][0]["reports"], coverage.required)
                self.assertEqual(len(coverage.required), 2)
                self.assertIn("Configure", coverage.setup_problem([]))
                self.assertEqual(quality["test_classes"][0]["module"], module)
                self.assertEqual(quality["migrations"][0]["locations"], [module + "/src/main/resources/db/migration"])
                rules = classification.file_rules(cfg["classification"])
                self.assertEqual(rules.category(path), "test")
                root = "it" if "pom.xml" in files else "integrationTest"
                self.assertEqual(rules.category(path.replace("src/test/", f"src/{root}/")), "test")
                self.assertEqual(rules.category(path.replace("src/test/", "src/main/")), "production")
                self.assertNotEqual(rules.category(path.replace("orders/", "unknown/")), "test")

    def test_invalid_nested_inventory_is_refused_before_a_check(self):
        from verrun import verification_coverage

        for files in (
                {"pom.xml": "<project><modules><module>services/api</module></modules></project>"},
                {"pom.xml": "<project><modules><module>services/api</module></modules></project>",
                 "services/api/pom.xml": "<project/>", "services/hidden/src/test/java/HiddenTest.java": TEST},
                {"settings.gradle": "include ':services:api'", "services/build.gradle": "",
                 "services/api/build.gradle": "", "services/api/src/test/java/ApiTest.java": TEST},
                {"settings.gradle": "include ':services:api'", "services/api/build.gradle": "project(':services:api')",
                 "services/api/src/test/java/ApiTest.java": TEST},
                {"settings.gradle": "include ':services:api'", "services/api/build.gradle": "project(path)",
                 "services/api/src/test/java/ApiTest.java": TEST}):
            with self.subTest(files=list(files)):
                coverage = verification_coverage.repository(None, files, read=files.__getitem__)
                self.assertTrue(coverage.problem)

    def test_nested_gradle_discovered_test_tasks_match_classification_and_integration_boundaries(self):
        from verrun import classification, intake, verification_coverage
        from verrun.core import load_config

        base = {
            **WRAPPER,
            "settings.gradle.kts": 'rootProject.name = "shop"\ninclude(":services:orders", ":services:billing")\n',
            "services/billing/build.gradle.kts": "",
            "services/orders/src/main/java/shop/Order.java": "package shop; public class Order {}\n",
            "services/orders/src/test/java/shop/OrderTest.java": TEST.replace("RateTest", "OrderTest"),
            "services/billing/src/main/java/shop/Bill.java": "package shop; public class Bill {}\n",
            "services/billing/src/test/java/shop/BillTest.java": TEST.replace("RateTest", "BillTest"),
        }
        for task in ("contractTest", "intTest", "integrationTest"):
            with self.subTest(task=task):
                files = {
                    **base,
                    "services/orders/build.gradle.kts": f'tasks.register<Test>("{task}") {{}}\n',
                }
                cfg = self.propose(files)
                table = self.table(cfg)
                row = table["services/orders"]
                report = f"services/orders/build/test-results/{task}/TEST-*.xml"
                declared = cfg["quality"]["checks"][0]["reports"].values()
                if task == "contractTest":
                    self.assertEqual(row["unit_sources"], ["src/test", "src/contractTest"])
                    self.assertEqual(row["integration_sources"], [])
                    self.assertEqual(row["integration_reports"], [])
                    self.assertIn(report, row["unit_reports"])
                    self.assertEqual(verification_coverage.integration_groups(cfg["quality"], declared), set())
                    cov = verification_coverage.repository(None, files, read=files.__getitem__)
                    self.assertFalse(verification_coverage.integration_requirements(cov, cfg["quality"]))
                    cov_mig = verification_coverage.repository(None, files, read=files.__getitem__)
                    self.assertTrue(verification_coverage.integration_requirements(cov_mig, cfg["quality"], migration=True))
                    self.assertIn("integration_reports", cov_mig.problem)
                else:
                    self.assertEqual(row["unit_sources"], ["src/test"])
                    self.assertEqual(row["integration_sources"], [f"src/{task}"])
                    self.assertEqual(row["integration_reports"], [report])
                    self.assertEqual(verification_coverage.integration_groups(cfg["quality"], declared), {report})

                rules = classification.file_rules(cfg["classification"])
                test_file = f"services/orders/src/{task}/java/shop/OrderContract.java"
                sibling_prod = "services/billing/src/main/java/shop/Bill.java"
                self.assertEqual(rules.category(test_file), "test")
                self.assertTrue(rules.writable_test(test_file))
                if task == "contractTest":
                    self.assertFalse(rules.writable_test(test_file.replace("/java/", "/")))
                    self.assertFalse(rules.writable_test(test_file.replace("/java/", "/resources/")))
                self.assertEqual(rules.category(sibling_prod), "production")
                self.assertTrue(rules.writable_production(sibling_prod))
                sibling_task_file = f"services/billing/src/{task}/java/shop/BillContract.java"
                self.assertEqual(rules.category(sibling_task_file), "other")
                self.assertFalse(rules.writable_test(sibling_task_file))
                self.assertEqual(rules.category("services/orders/src/arbitrary/java/shop/ArbitraryTest.java"), "other")
                self.assertEqual(rules.category(f"services/unknown/src/{task}/java/shop/UnknownTest.java"), "other")

                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    for name, text in files.items():
                        path = root / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(text)
                        if name == "gradlew":
                            path.chmod(0o755)
                    # Write the proposed TOML and validate scope through intake.validate_scope.
                    proposal_result = gradle.recognise(root, sorted(files), files.__getitem__, "shop", set(files))
                    self.assertIsInstance(proposal_result, dict)
                    settings = root / ".verrun/verrun.toml"
                    settings.parent.mkdir(parents=True, exist_ok=True)
                    settings.write_text(proposal_result["text"])
                    loaded_cfg = load_config(settings, include_local=False)
                    intake.validate_scope(root, loaded_cfg, {
                        "paths": [],
                        "test_files": [test_file],
                        "implementation_files": [sibling_prod],
                        "verification": "green",
                    })

        for alias in ("main", "Main", "MAIN"):
            with self.subTest(alias=alias):
                main_task = self.propose({
                    **base,
                    "services/orders/build.gradle.kts": f'tasks.register<Test>("{alias}") {{}}\n',
                })
                self.assertIsInstance(main_task, str)
                self.assertIn("src/main", main_task)

    def test_review_checks_shows_new_gradle_contract_test_directory_without_writing_until_confirmed(self):
        import subprocess
        from verrun import initialize, review_checks
        from verrun.core import ENGINE

        files = {
            **WRAPPER,
            "settings.gradle.kts": 'rootProject.name = "shop"\ninclude(":services:orders", ":services:billing")\n',
            "services/orders/build.gradle.kts": "",
            "services/billing/build.gradle.kts": "",
            "services/orders/src/main/java/shop/Order.java": "package shop; public class Order {}\n",
            "services/orders/src/test/java/shop/OrderTest.java": TEST.replace("RateTest", "OrderTest"),
            "services/billing/src/main/java/shop/Bill.java": "package shop; public class Bill {}\n",
            "services/billing/src/test/java/shop/BillTest.java": TEST.replace("RateTest", "BillTest"),
            "README.md": "# Shop\n",
            "AGENTS.md": "# Agents\n",
            ".gitignore": "build/\n.gradle/\n.verrun/local/\n",
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                if name == "gradlew":
                    path.chmod(0o755)
            for cmd in (
                ["git", "init", "-q"],
                ["git", "config", "user.name", "Fixture"],
                ["git", "config", "user.email", "f@example.invalid"],
                ["git", "add", "."],
                ["git", "commit", "-qm", "base"],
            ):
                subprocess.run(cmd, cwd=root, check=True)
            self.assertEqual(initialize.init(root, ENGINE, accept=True, out=lambda _: None), 0)
            subprocess.run(["git", "add", "-A"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "setup"], cwd=root, check=True)

            (root / "services/orders/build.gradle.kts").write_text('tasks.register<Test>("contractTest") {}\n')
            subprocess.run(["git", "add", "services/orders/build.gradle.kts"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "add contractTest"], cwd=root, check=True)

            settings = root / ".verrun/verrun.toml"
            before = settings.read_bytes()

            lines_none = []
            self.assertEqual(review_checks.run(root, ENGINE, ask=None, out=lines_none.append), 0)
            output_none = "\n".join(lines_none)
            self.assertEqual(settings.read_bytes(), before)
            self.assertIn("services/orders/src/contractTest", output_none)
            self.assertIn("Nothing was written", output_none)

            lines_no = []
            self.assertEqual(review_checks.run(root, ENGINE, ask=lambda _: "n", out=lines_no.append), 0)
            self.assertEqual(settings.read_bytes(), before)
            self.assertIn("Nothing was written.", "\n".join(lines_no))

            lines_json = []
            self.assertEqual(review_checks.run(root, ENGINE, ask=lambda _: "y", as_json=True, out=lines_json.append), 0)
            self.assertEqual(settings.read_bytes(), before)

            lines_yes = []
            self.assertEqual(review_checks.run(root, ENGINE, ask=lambda _: "y", out=lines_yes.append), 0)
            updated = tomllib.loads(settings.read_text())
            for language in ("java", "kotlin"):
                self.assertIn(f"services/orders/src/contractTest/{language}",
                              updated["classification"]["test_directories"])
