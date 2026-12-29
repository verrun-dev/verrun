"""Tooling tests must not substitute for an application's build during init."""
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, proposal_runtime, verification_coverage

FAILSAFE = """<build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId>
<configuration><skipITs>${skipITs}</skipITs></configuration>
<executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals>
</execution></executions></plugin></plugins></build>"""


class MixedBuildTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.shared = self.root / initialize.SHARED
        self.lines = []
        self.put("docs/helper.py", "answer = 42")
        self.put("scripts/tests/test_helper.py", "import unittest")
        self.put("pom.xml", "<project><modules><module>app</module></modules></project>")
        self.put("app/pom.xml", "<project><properties><skipITs>true</skipITs></properties>" + FAILSAFE + "</project>")
        self.put("app/src/main/kotlin/Price.kt", "class Price")
        self.put("app/src/test/kotlin/PriceTest.kt", "class PriceTest")
        self.put("app/src/test/kotlin/PriceIT.kt", "class PriceIT")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")

    def test_enablement_is_not_an_automatic_proposal(self):
        for ask, accept in ((None, False), (None, True), (self.fail, True)):
            self.assertFalse(initialize.offer_checks(self.root, ask, self.lines.append, accept=accept))
            self.assertIn("Maven Failsafe", "\n".join(self.lines))
            self.assertIn("Run verrun init interactively", "\n".join(self.lines))
            self.assertFalse(self.shared.exists())

    def test_one_explicit_choice_enables_only_the_full_check(self):
        questions = []

        def answer(prompt):
            questions.append(prompt)
            return "yes"

        self.assertTrue(initialize.offer_checks(self.root, answer, self.lines.append))
        self.assertEqual(len(questions), 1)
        self.assertIn("Enable integration tests", questions[0])
        self.assertIn("-DskipITs=false", "\n".join(self.lines))
        settings = tomllib.loads(self.shared.read_text())
        quality = settings["quality"]
        self.assertEqual(quality["modules"], ["app"])
        self.assertEqual(settings["classification"]["source_extensions"], [".kt"])
        self.assertNotIn("scripts/", settings["workspace"]["prefixes"])
        self.assertNotIn("-DskipITs=false", quality["red"]["argv"])
        check, = quality["checks"]
        self.assertEqual(check["argv"].count("-DskipITs=false"), 1)
        self.assertEqual(check["argv"][-2:], ["clean", "verify"])
        self.assertEqual(set(check["reports"]), {"app-unit", "app-integration"})
        coverage = verification_coverage.repository(self.root, initialize.tracked(self.root))
        self.assertIsNone(coverage.setup_problem([check]))
        self.assertIn("skipITs", coverage.setup_problem([dict(check, argv=["mvn", "verify"])]))
        self.assertFalse((self.root / "app/target").exists())

    def test_enter_keeps_read_only_settings_and_does_not_select_python(self):
        self.put(initialize.SHARED, 'schema_version = 2\nproject = "demo"\nbuild_verification = "unsupported"')
        before = self.shared.read_bytes()
        self.assertFalse(initialize.offer_checks(self.root, lambda _: "", self.lines.append))
        self.assertIn("a Maven project", "\n".join(self.lines))
        self.assertNotIn("a Python project", "\n".join(self.lines))
        self.assertEqual(self.shared.read_bytes(), before)

    def test_literal_skip_is_never_overridden_even_if_a_pytest_helper_matches(self):
        self.put("app/pom.xml", "<project>" + FAILSAFE.replace("${skipITs}", "true") + "</project>")
        self.put("scripts/tests/test_helper.py", "def test_helper(): pass")
        self.assertFalse(initialize.offer_checks(self.root, self.fail, self.lines.append))
        self.assertIn("literal skipITs=true", "\n".join(self.lines))
        self.assertFalse(self.shared.exists())

    def test_valid_build_outranks_helpers_but_real_python_project_stays_selectable(self):
        self.put("app/pom.xml", "<project/>")
        names = initialize.candidates(self.root)
        only, = proposal_runtime.run_proposals(self.root, names, names)
        self.assertEqual(only["shape"], "a Maven project")
        self.put("src/pricing.py", "price = 42")
        names = initialize.candidates(self.root)
        self.assertEqual([p["shape"] for p in proposal_runtime.run_proposals(self.root, names, names)],
                         ["a Maven project", "a Python project tested with unittest"])

    def test_unrelated_pom_and_an_example_do_not_block_python(self):
        self.put("pom.xml", "<project/>")
        (self.root / "app/pom.xml").unlink()
        (self.root / "app/src/main/kotlin/Price.kt").unlink()
        self.put("examples/src/main/kotlin/Example.kt", "class Example")
        names = initialize.candidates(self.root)
        only, = proposal_runtime.run_proposals(self.root, names, names)
        self.assertEqual(only["shape"], "a Python project tested with unittest")

    def test_linter_metadata_alone_does_not_make_tooling_an_application(self):
        self.put("pyproject.toml", "[tool.ruff]\nline-length = 120")
        self.put("app/pom.xml", "<project>" + FAILSAFE.replace("${skipITs}", "true") + "</project>")
        self.assertFalse(initialize.offer_checks(self.root, None, self.lines.append, accept=True))
        self.assertIn("literal skipITs=true", "\n".join(self.lines))
        self.assertFalse(self.shared.exists())

    def test_nested_leaf_gets_its_own_integration_group(self):
        self.put("pom.xml", "<project><modules><module>services</module></modules></project>")
        self.put("services/pom.xml", "<project><packaging>pom</packaging><artifactId>services</artifactId>"
                 "<modules><module>app</module></modules></project>")
        (self.root / "app").rename(self.root / "services/app")
        self.put("services/app/pom.xml", "<project><groupId>shop</groupId><artifactId>app</artifactId>"
                 "<properties><skipITs>true</skipITs></properties>" + FAILSAFE + "</project>")
        self.assertTrue(initialize.offer_checks(self.root, lambda _: "yes", self.lines.append), self.lines)
        quality = tomllib.loads(self.shared.read_text())["quality"]
        self.assertEqual(quality["modules"], ["services/app"])
        check, = quality["checks"]
        self.assertIn("-DskipITs=false", check["argv"])
        self.assertIn("services/app/target/failsafe-reports/TEST-*.xml", check["reports"].values())

    def test_gradle_problem_is_not_hidden_by_tooling(self):
        (self.root / "pom.xml").unlink()
        (self.root / "app/pom.xml").unlink()
        self.put("build.gradle.kts", 'plugins { java }')
        self.put("settings.gradle.kts", 'include("app")')
        self.put("app/build.gradle.kts", 'plugins { java }')
        names = initialize.candidates(self.root)
        found = proposal_runtime.run_proposals(self.root, names, names)
        self.assertIsInstance(found, str)
        self.assertIn("gradle", found.lower())
        self.assertIn("scripts/", found)

    def test_choosing_python_cannot_omit_required_jvm_reports(self):
        self.put("src/pricing.py", "price = 42")
        for choice in ("2", "a Python project tested with unittest"):
            with self.subTest(choice=choice):
                answers = iter([choice, ""])  # it is not among the choices: only the Maven build can be saved
                self.lines.clear()
                self.assertFalse(initialize.offer_checks(self.root, lambda _: next(answers), self.lines.append))
                self.assertIn("cannot verify the repository", "\n".join(self.lines))
                self.assertFalse(self.shared.exists())
        answers = iter(["yes"])
        self.assertTrue(initialize.offer_checks(self.root, lambda _: next(answers), self.lines.append))
        self.assertIn("-DskipITs=false", self.shared.read_text())

    def test_declined_jvm_build_still_requires_its_reports_alongside_real_python_code(self):
        self.put("src/pricing.py", "price = 42")
        self.put("app/pom.xml", "<project>" + FAILSAFE.replace("${skipITs}", "true") + "</project>")
        self.assertFalse(initialize.offer_checks(self.root, None, self.lines.append, accept=True))
        self.assertIn("literal skipITs=true", "\n".join(self.lines))
        self.assertFalse(self.shared.exists())

    def test_a_nested_python_app_must_not_become_one_large_test_directory(self):
        self.put("app/pom.xml", "<project/>")
        (self.root / "scripts/tests/test_helper.py").unlink()
        self.put("analytics/src/forecast.py", "answer = 42")
        self.put("analytics/tests/test_forecast.py", "import unittest")
        names = initialize.candidates(self.root)
        only, = proposal_runtime.run_proposals(self.root, names, names)
        self.assertEqual(only["shape"], "a Maven project")
