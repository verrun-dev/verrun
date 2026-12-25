"""An empty repository gets a whole plan before a yes, and a Spring Boot service named after the owner's own subject."""
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_starter as fixtures
from verrun import plugin_contract, project_start, proposal_runtime
from verrun.core import Blocked
from verrun.technologies import spring_boot

LABEL = spring_boot.STARTER
NUMBER = str([item.STARTER for item in proposal_runtime.starters()].index(LABEL) + 1)


class SpringBootStarterTest(fixtures.Starter):
    def test_the_whole_plan_is_shown_before_anything_is_written(self):
        repo = self.repository("shop-api", {"README.md": "# Shop\n"})
        seen = []

        def decline():
            seen.append(self.outside_verrun(repo))
            return "n"

        code, text, _ = self.run_init(repo, [NUMBER, "delivery note", "", "", "", decline])
        self.assertEqual(code, 1, text)
        self.assertEqual((seen, self.outside_verrun(repo)), ([["README.md"]], ["README.md"]))
        plan = text[text.index("These files would be written"):text.index("----- ")]
        for part in ("14 new, 1 kept", "src/main/java/demo/deliverynotes/DeliveryNoteController.java",
                     "Checks        mvn -B -ntp clean verify", "Dependencies  named in pom.xml", "init does not"):
            self.assertIn(part, plan)

    def test_a_yes_writes_a_project_maven_recognises_and_a_repeat_changes_nothing(self):
        repo = self.repository("shop-api")
        code, text, _ = self.run_init(repo, [NUMBER, "", "", "", "Takes orders.", "y"], {fixtures.SETTINGS_QUESTION: "y"})
        self.assertEqual(code, 0, text)
        self.assertIn("pom.xml at the top of the repository: a Maven project", self.proposal(repo)["evidence"][0]
                      + str(self.proposal(repo)))
        self.assertIn("Takes orders.", (repo / "AGENTS.md").read_text())
        self.assertIn('new feature "What you want" --describe', text)
        before = {name: (repo / name).read_bytes() for name in self.files(repo)}
        self.run_init(repo, [])
        self.assertEqual({name: (repo / name).read_bytes() for name in self.files(repo)}, before)

    def test_an_unusable_subject_is_asked_again_and_enter_takes_the_example(self):
        repo = self.repository("shop-api")
        _, text, asked = self.run_init(repo, [NUMBER, "string", "../x", "", "", "", "", "n"])
        self.assertEqual(sum("first thing the service manages" in question for question in asked), 3)
        self.assertIn("demo/orders/Order.java", text)

    def test_a_yes_to_http_puts_wiremock_in_the_plan(self):
        _, text, asked = self.run_init(self.repository("shop-api"), [NUMBER, "", "y", "", "", "n"])
        self.assertIn("[y/N]", asked[2])
        self.assertIn("20 new", text)
        self.assertIn("src/test/java/demo/pricing/PriceLookupClientTest.java", text)

    def test_a_yes_to_postgresql_says_it_needs_docker_and_gives_the_integration_tests_their_own_report(self):
        repo = self.repository("shop-api")
        code, text, asked = self.run_init(repo, [NUMBER, "", "", "y", "", "y"], {fixtures.SETTINGS_QUESTION: "y"})
        self.assertEqual(code, 0, text)
        self.assertIn("needs Docker in every full check", " ".join(asked[3].split()))
        self.assertIn("[y/N]", asked[3])
        self.assertIn("src/test/java/demo/orders/OrderPostgresIT.java", text)
        settings = (repo / ".verrun/verrun.toml").read_text()
        self.assertIn('reports."unit" = "target/surefire-reports/TEST-*.xml"', settings)
        self.assertIn('reports."integration" = "target/failsafe-reports/TEST-*.xml"', settings)

    def test_a_starter_without_a_subject_asks_what_it_asked_before(self):
        _, _, asked = self.run_init(self.repository(), ["1", "", "n"])
        self.assertEqual(len(asked), 3, asked)

    def test_a_technology_named_in_the_readme_is_only_a_hint(self):
        repo = self.repository(files={"README.md": "An API with Spring Boot and Maven.\n"})
        _, text, _ = self.run_init(repo, [""])
        self.assertIn(f"README.md mentions Spring Boot Maven, so {LABEL} may fit.", text)
        self.assertEqual(self.outside_verrun(repo), ["README.md"])


class GeneratedServiceTest(unittest.TestCase):
    def generated(self, subject, options=("http",)):
        return spring_boot.starter("Shop API", "", subject, options)[1]

    def test_every_name_follows_the_subject_and_no_placeholder_is_left(self):
        for subject, package, path, table in (("Order", "orders", "/orders", "order_record"),
                                              ("DeliveryCategory", "deliverycategories", "/delivery-categories",
                                               "delivery_category_record"), ("Box", "boxes", "/boxes", "box_record")):
            with self.subTest(subject=subject):
                files = self.generated(subject)
                self.assertIn(f'@RequestMapping("{path}")', files[f"src/main/java/demo/{package}/{subject}Controller.java"])
                self.assertIn(f"exists {table} (", files["src/main/resources/schema.sql"])
                for name, text in files.items():
                    self.assertIsNone(re.search(r"@[A-Z]{3,}@", text), name)
                    if name.endswith(".java"):
                        declared = re.search(r"(?:class|record) (\w+)", text)[1]
                        self.assertEqual(name.rsplit("/", 1)[1], declared + ".java")
                        self.assertIn(f"package {name.split('/java/')[1].rsplit('/', 1)[0].replace('/', '.')};", text)

    def test_the_http_example_is_added_only_when_asked_for_and_never_replaces_a_file(self):
        for subject in ("Order", "Price", "Pricing"):
            with self.subTest(subject=subject):
                plain, extended = self.generated(subject, ()), self.generated(subject)
                self.assertEqual(len(extended) - len(plain), 5)
                self.assertNotIn("wiremock", "".join(plain.values()).lower())
                self.assertNotIn("prices:", plain["src/main/resources/application.yml"])
                changed = {name for name in plain if plain[name] != extended[name]}
                self.assertEqual(changed, {"pom.xml", "README.md", "src/main/resources/application.yml"})
        pom = extended["pom.xml"].split("<artifactId>wiremock-standalone</artifactId>")[1].split("</dependency>")[0]
        self.assertIn("<scope>test</scope>", pom)

    def test_postgresql_in_docker_is_added_only_when_asked_for_and_only_for_tests(self):
        for subject in ("Order", "Container"):
            with self.subTest(subject=subject):
                plain, extended = self.generated(subject, ()), self.generated(subject, ("postgres",))
                added, = set(extended) - set(plain)
                self.assertTrue(added.endswith(f"/{subject}PostgresIT.java"), added)
                self.assertEqual({name for name in plain if plain[name] != extended[name]},
                                 {"pom.xml", "README.md", "AGENTS.md"})
                self.assertNotIn("testcontainers", "".join(plain.values()).lower())
                self.assertIn("    mvn test\n", plain["AGENTS.md"])
                self.assertIn("    mvn verify\n", extended["AGENTS.md"])
        for artifact in ("spring-boot-testcontainers", "testcontainers-junit-jupiter", "testcontainers-postgresql"):
            dependency = extended["pom.xml"].split(f"<artifactId>{artifact}</artifactId>")[1].split("</dependency>")[0]
            self.assertIn("<scope>test</scope>", dependency)
        # Verrun stops on a skipped test, and a test that falls back to another database proves nothing.
        self.assertNotIn("disabledWithoutDocker", extended[added])
        self.assertIn("@ServiceConnection", extended[added])
        self.assertNotIn("@ActiveProfiles", extended[added])

    def test_both_examples_fit_together(self):
        files = self.generated("Order", ("http", "postgres"))
        for expected in ("wiremock-standalone", "testcontainers-postgresql", "maven-failsafe-plugin"):
            self.assertEqual(files["pom.xml"].count(expected), 1)
        self.assertEqual(len(files), len(self.generated("Order", ())) + 6)

    def test_h2_is_only_for_tests_and_no_password_is_written(self):
        files = self.generated("Order")
        h2 = files["pom.xml"].split("<artifactId>h2</artifactId>")[1].split("</dependency>")[0]
        self.assertIn("<scope>test</scope>", h2)
        self.assertNotIn("h2", files["src/main/resources/application.yml"])
        self.assertIn("${DATABASE_PASSWORD:}", files["src/main/resources/application.yml"])
        self.assertIn('@ActiveProfiles("h2")', files["src/test/java/demo/orders/OrderApiTest.java"])
        self.assertIn("H2 does not\nprove PostgreSQL's", files["README.md"])


class RulesTest(unittest.TestCase):
    def test_a_subject_becomes_a_type_name_or_is_refused(self):
        for answer, name in (("order", "Order"), ("delivery note", "DeliveryNote"), ("OrderLine", "OrderLine"),
                             ("string", None), ("Service", None), ("a", None), ("one two three", None),
                             ("ordre/x", None), ("blåbær", None), ("x1", None), ("A" * 40, None)):
            with self.subTest(answer=answer):
                self.assertEqual(project_start.subject_name(answer), name)

    def test_an_equal_match_gives_no_hint(self):
        labels = ("Maven with Java 21", "Gradle with Java 17", "Go with go test")
        self.assertIsNone(project_start.named_in_documents({"README.md": "Java. Go to the door."}, labels))
        self.assertEqual(project_start.named_in_documents({"README.md": "Java and Gradle"}, labels),
                         ("Gradle with Java 17", "README.md", "Gradle Java"))

    def test_the_worker_passes_the_subject_only_where_a_starter_asks(self):
        found = {item.STARTER: item for item in proposal_runtime.starters()}
        self.assertEqual({label for label, item in found.items() if item.subject}, {LABEL})
        self.assertIn("src/main/java/demo/invoices/Invoice.java", found[LABEL].starter("x", "", "Invoice")[1])
        self.assertIn("pom.xml", found["Maven with Java 21"].starter("x", "")[1])

    def test_metadata_with_too_many_parts_is_refused(self):
        entry = ["verrun.technologies.x", "X", "Order", [["http", "Over HTTP"]]]
        plugin_contract.validate("metadata", {"languages": [], "starters": [entry]})
        for last in ("more", [], [["http"]], [["http", ""]], [["http", "x", "y"]]):
            with self.subTest(last=last), self.assertRaises(Blocked):
                plugin_contract.validate("metadata", {"languages": [], "starters": [[*entry[:3], last]]})
        with self.assertRaises(Blocked):
            plugin_contract.validate("metadata", {"languages": [[".kts", "Kotlin", "x"]], "starters": []})


if __name__ == "__main__":
    unittest.main()
