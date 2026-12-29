"""Gradle proposal, setup and evidence checks on synthetic projects. No Gradle process."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import verification_coverage as coverage
from verrun.core import load_config
from verrun.technologies import gradle

UNIT = "build/test-results/test/TEST-*.xml"
INTEGRATION = "build/test-results/integrationTest/TEST-*.xml"
CUSTOM = "inventory/build/test-results/intTest/TEST-*.xml"
WRAPPER = {"gradlew": "#!/bin/sh\nexit 1\n", "gradle/wrapper/gradle-wrapper.jar": "",
           "gradle/wrapper/gradle-wrapper.properties": ""}
MODULES = {"settings.gradle.kts": 'include("inventory", "money", "model")',
           "inventory/build.gradle.kts": "plugins { java }", "money/build.gradle": "apply plugin: 'java'",
           "model/build.gradle": "", "model/src/main/java/Order.java": "",
           "inventory/src/test/kotlin/PriceTest.kt": "", "money/src/test/java/PriceTest.java": ""}


class GradleCoverageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def put(self, files):
        for name, value in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
            if name == "gradlew":
                path.chmod(0o755)

    def verify_proposal(self, files):
        files = {**WRAPPER, **files}
        self.put(files)
        proposed = gradle.recognise(self.root, sorted(files), files.__getitem__, "shop", set(files))
        self.assertIsInstance(proposed, dict, proposed)
        settings = self.root / "verrun.toml"
        settings.write_text(proposed["text"])
        options = load_config(settings, include_local=False)["quality"]
        check, = options["checks"]
        for command in (check, options["red"]):
            self.assertEqual(command["argv"].count("--no-build-cache"), 1)
        found = coverage.repository(self.root, files)
        coverage.integration_requirements(found, options)
        self.assertIsNone(found.setup_problem([check]))
        self.assertEqual(set(check["reports"].values()), set(found.required.values()))
        return check

    def test_integration_test_is_run_even_if_not_wired_to_build(self):
        for script in ('tasks.register<Test>("integrationTest")', 'tasks.named("integrationTest")',
                       "testing { suites { integrationTest(JvmTestSuite) {} } }"):
            with self.subTest(script=script):
                check = self.verify_proposal({"build.gradle.kts": script, "src/test/java/AppTest.java": ""})
                self.assertEqual(check["argv"][-3:], ["clean", "build", "integrationTest"])
                self.assertEqual(check["reports"], {"unit": UNIT, "integration": INTEGRATION})

    def test_custom_tasks_are_invoked_once_in_the_owning_project_with_separate_reports(self):
        check = self.verify_proposal({**MODULES, "gradle.properties": "org.gradle.caching=true",
                                      "inventory/src/intTest/kotlin/CheckoutIT.kt": "",
                                      "inventory/build.gradle.kts": """
val intTest by sourceSets.creating
tasks.register<Test>("intTest") { testClassesDirs = intTest.output.classesDirs }
tasks.named<Test>("intTest") { useJUnitPlatform() }
val e2eTest by tasks.registering(Test::class)
""", "money/build.gradle": """
task itest(type: Test) { }
tasks.register('functionalTest', Test) { }
"""})
        self.assertEqual(check["argv"][-6:], ["clean", "build", ":inventory:e2eTest", ":inventory:intTest",
                                              ":money:functionalTest", ":money:itest"])
        self.assertEqual(set(check["reports"].values()),
                         {"inventory/" + UNIT, "money/" + UNIT, CUSTOM,
                          "inventory/build/test-results/e2eTest/TEST-*.xml",
                          "money/build/test-results/itest/TEST-*.xml",
                          "money/build/test-results/functionalTest/TEST-*.xml"})

    def test_omitted_module_is_not_hidden_by_a_passing_sibling_and_sources_without_tests_are_ignored(self):
        self.put(MODULES)
        found = coverage.repository(self.root, MODULES)
        self.assertEqual(set(found.required.values()), {"inventory/" + UNIT, "money/" + UNIT})
        partial = [{"name": "GRADLE", "reports": {"inventory": "inventory/" + UNIT}}]
        self.assertIn("money/" + UNIT, found.setup_problem(partial))

    def test_renaming_or_removing_a_test_task_must_not_erase_approved_evidence(self):
        files = {**MODULES, "inventory/build.gradle.kts": 'tasks.register<Test>("intTest")'}
        self.put(files)
        reports = {"inventory": "inventory/" + UNIT, "money": "money/" + UNIT}
        options = {"checks": [{"name": "GRADLE", "reports": reports}]}
        found = coverage.repository(self.root, files)
        self.assertIn(CUSTOM, found.setup_problem(options["checks"]) or "")
        manifest = {name: {"kind": "F"} for name in files}
        for build in ("plugins { java }", 'tasks.register<Test>("functionalTest")'):
            with self.subTest(build=build):
                task = coverage.task_coverage(self.root, options, manifest, {"inventory/build.gradle.kts": build}, {})
                self.assertIsNotNone(task)
                self.assertIn(CUSTOM, task.setup_problem(options["checks"]))
                if "functionalTest" in build:
                    self.assertIn("inventory/build/test-results/functionalTest/TEST-*.xml", task.required.values())

    def test_undecidable_root_task_cannot_disappear_from_the_candidate_check(self):
        self.put(MODULES)
        manifest = {name: {"kind": "F"} for name in MODULES}
        reports = {"inventory": "inventory/" + UNIT, "money": "money/" + UNIT}
        options = {"checks": [{"name": "GRADLE", "reports": reports}]}
        edits = {"build.gradle.kts": 'tasks.register<Test>("intTest")'}
        found = coverage.task_coverage(self.root, options, manifest, edits, {})
        self.assertIsNotNone(found)
        self.assertIn("manual report configuration", found.setup_problem(options["checks"]))

    def test_no_extra_tasks_for_comments_examples_unit_configuration_or_unrelated_tasks(self):
        script = """
// task itest(type: Test) {}
/* tasks.register<Test>("intTest") */
println("task pretend(type: Test)")
tasks.register("sync", Copy::class)
tasks.named<Test>("test") { useJUnitPlatform() }
tasks.withType<Test> { useJUnitPlatform() }
"""
        files = {**MODULES, "inventory/build.gradle.kts": script}
        check = self.verify_proposal(files)
        self.assertEqual(check["argv"][-2:], ["clean", "build"])
        self.assertEqual(check["reports"], {"inventory": "inventory/" + UNIT, "money": "money/" + UNIT})


if __name__ == "__main__":
    unittest.main()
