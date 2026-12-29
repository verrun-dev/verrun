"""Exercise repository verification with generated metadata and local Python report writers."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, verification_coverage
from verrun import main as app

HEADING = "VERRUN · Repository verification"
UNIT = "target/surefire-reports/TEST-*.xml"
IT = "target/failsafe-reports/TEST-*.xml"
GRADLE_UNIT = "build/test-results/test/TEST-*.xml"
GRADLE_IT = "build/test-results/integrationTest/TEST-*.xml"
REPORT = '<testsuite name="Fixture" tests="1" failures="0" errors="0" skipped="0"><testcase name="t"/></testsuite>'
PLUGIN = """<plugin><artifactId>maven-failsafe-plugin</artifactId>{config}
    <executions><execution>{phase}<goals><goal>integration-test</goal><goal>verify</goal></goals>
    </execution></executions></plugin>"""


class RepositoryVerification(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.put(".gitignore", "target/\nbuild/\n.verrun/local/\n")
        self.put("README.md", "# Fixture\n")
        self.put("AGENTS.md", "# Fixture guidance\n")
        self.put("src/test/java/UnitTest.java", "class UnitTest {}\n")
        self.put("src/main/java/Example.java", "class Example {}\n")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def pom(self, *, size=0, plugin=True, props="", config="", phase=""):
        filler = "<!-- " + "x" * size + " -->"
        build = ("<build><plugins>" + PLUGIN.format(config=config, phase=phase) + "</plugins></build>"
                 if plugin else "")
        self.put("pom.xml", f"<project>{filler}{props}{build}</project>")

    def cli(self, *args):
        out, err = StringIO(), StringIO()
        with patch.object(app, "at_terminal", return_value=False), patch.object(
                app, "Providers", side_effect=AssertionError("unexpected provider")), patch.dict(
                "os.environ", {"VERRUN_TECHNOLOGIES": ""}), redirect_stdout(out), redirect_stderr(err):
            code = app.main(list(args), self.root)
        return code, out.getvalue(), err.getvalue()

    def settings(self, groups, written):
        lines = ["from pathlib import Path"]
        for pattern, report in written.items():
            path = pattern.replace("*", "Fixture")
            lines += [f"Path({path!r}).parent.mkdir(parents=True, exist_ok=True)",
                      f"Path({path!r}).write_text({report!r})"]
        argv = json.dumps(["python3", "-B", "-c", "\n".join(lines)])
        reports = ", ".join(f"{key} = {json.dumps(value)}" for key, value in groups.items())
        reports = f"reports = {{ {reports} }}\n" if reports else ""
        self.put(".verrun/verrun.toml", f"""schema_version = 2
project = "fixture"
[quality]
diff = ["git", "diff", "--check"]
build_directories = ["target", "build"]
[quality.red]
argv = ["python3", "-B", "fixture.py", "{{test_file}}"]
reports = "target/red.xml"
[[quality.checks]]
name = "FIXTURE"
argv = {argv}
{reports}[workspace]
files = ["pom.xml", "build.gradle.kts"]
prefixes = ["src/"]
[classification]
source_extensions = [".java"]
production_directories = ["src/main"]
test_directories = ["src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
""")

    def test_init_proposes_both_maven_groups_from_metadata_after_byte_22000(self):
        self.pom(size=22500)
        code, out, err = self.cli("init", "--accept-proposal")
        self.assertEqual(code, 0, out + err)
        settings = tomllib.loads((self.root / ".verrun/verrun.toml").read_text())
        self.assertEqual(settings["quality"]["checks"][0]["reports"], {"unit": UNIT, "integration": IT})
        sample = initialize.text_of(self.root, "pom.xml", initialize.LIMITS["document"])
        self.assertTrue(sample.endswith("[... cut at 16384 bytes]"))
        self.assertNotIn("maven-failsafe-plugin", sample)

    def test_check_verifies_both_groups_and_review_displays_coverage_without_running(self):
        self.pom(phase="<phase>integration-test</phase>")
        self.settings({"unit": UNIT, "integration": IT}, {UNIT: REPORT, IT: REPORT})
        code, out, err = self.cli("check")
        self.assertEqual(code, 0, out + err)
        self.assertIn(HEADING, out)
        self.assertIn("VERIFIED", out)
        self.assertIn("Surefire", out)
        self.assertIn("Failsafe", out)
        code, out, err = self.cli("init", "--review-checks")
        self.assertEqual(code, 0, out + err)
        self.assertIn(HEADING, out)
        self.assertNotIn("[FIXTURE] Exit", out + err)

    def test_exit_zero_cannot_replace_integration_reports(self):
        self.pom()
        for groups, written in (
            ({"unit": UNIT}, {UNIT: REPORT}),
            ({"unit": UNIT, "integration": IT}, {UNIT: REPORT}),
            ({"unit": UNIT, "integration": IT},
             {UNIT: REPORT, IT: '<testsuite name="Empty" tests="0" failures="0" errors="0"/>'}),
            ({"unit": UNIT, "integration": IT}, {UNIT: REPORT, IT: REPORT.replace('skipped="0"', 'skipped="1"')
                                                 .replace('<testcase name="t"/>', '<testcase name="t"><skipped/></testcase>')}),
            ({"unit": UNIT, "integration": IT}, {UNIT: REPORT, IT: REPORT.replace('failures="0"', 'failures="1"')
                                                 .replace('<testcase name="t"/>', '<testcase name="t"><failure/></testcase>')}),
        ):
            with self.subTest(groups=groups, written=list(written)):
                self.settings(groups, written)
                code, out, err = self.cli("check", "--json")
                self.assertEqual(code, 1, out + err)
                found = json.loads(out)
                self.assertFalse(found["passed"])
                self.assertNotEqual(found["verification_coverage"]["status"], "VERIFIED")
                if "integration" in groups:
                    self.assertEqual(found["checks"][0]["exit_code"], 0)
                else:
                    self.assertEqual(found["checks"], [])

    def test_ordinary_maven_still_passes_with_its_single_group(self):
        self.pom(plugin=False)
        self.settings({"tests": UNIT}, {UNIT: REPORT})
        code, out, err = self.cli("check")
        self.assertEqual(code, 0, out + err)
        self.assertIn(HEADING, out)
        self.assertIn("Check passed", out)

    def test_exit_only_check_keeps_its_exit_code_without_claiming_verified_tests(self):
        self.pom(plugin=False)
        self.settings({}, {})
        code, out, err = self.cli("check", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(json.loads(out)["verification_coverage"]["status"], "UNVERIFIED")

    def test_only_surefire_with_containers_needs_the_same_registration_before_green(self):
        self.put("pom.xml", "<project><dependencies><dependency><groupId>org.testcontainers</groupId>"
                 "<artifactId>postgresql</artifactId></dependency></dependencies></project>")
        self.settings({"unit": UNIT}, {UNIT: REPORT})
        path = self.root / ".verrun/verrun.toml"
        for registered in (False, True):
            if registered:
                path.write_text(path.read_text().replace("[quality]", f'[quality]\nintegration_reports = ["{UNIT}"]'))
            options = tomllib.loads(path.read_text())["quality"]
            coverage = verification_coverage.task_coverage(
                self.root, options, {"pom.xml": {"kind": "F"}}, {}, {"production_changed": True})
            problem = coverage.setup_problem(options["checks"])
            self.assertEqual(bool(problem), not registered)
            code, out, err = self.cli("check", "--json")
            self.assertEqual(code, int(not registered), out + err)
            result = json.loads(out)
            self.assertEqual(result["verification_coverage"]["status"],
                             "VERIFIED" if registered else "CONFIGURATION_REQUIRED")
            if not registered:
                self.assertEqual(result["checks"], [])
            code, out, err = self.cli("init", "--review-checks", "--json")
            self.assertEqual(code, 0, out + err)
            self.assertEqual(json.loads(out)["verification_coverage"]["problem"], problem)

    def test_first_assertion_is_visible_before_missing_integration_evidence(self):
        self.pom()
        failure = REPORT.replace('failures="0"', 'failures="1"').replace(
            '<testcase name="t"/>', '<testcase name="refund"><failure type="AssertionError" '
            'message="expected 400 but was 200"/></testcase>')
        self.settings({"unit": UNIT, "integration": IT}, {UNIT: failure})
        code, out, err = self.cli("check")
        self.assertEqual(code, 1, out + err)
        self.assertLess(out.index("refund"), out.index("MISSING_EVIDENCE"))
        self.assertLess(out.index("expected 400 but was 200"), out.index("MISSING_EVIDENCE"))
        self.assertIn(IT, out)
        code, out, err = self.cli("check", "--json")
        result = json.loads(out)
        self.assertEqual(result["verification_coverage"]["status"], "MISSING_EVIDENCE")
        self.assertIn("expected 400 but was 200", result["stopped"])

    def test_failed_build_names_the_test_and_the_absent_report_without_blame_for_passing_groups(self):
        self.pom()
        other = "target/other/failsafe-reports/TEST-*.xml"
        broken = ('<testsuite name="ContractTest" tests="2" failures="0" errors="1" skipped="1">'
                  '<testcase name="endpoints"><error message="contract missing"/></testcase>'
                  '<testcase name="later"><skipped/></testcase></testsuite>')
        self.settings({"other": other, "unit": UNIT, "integration": IT}, {other: REPORT, UNIT: broken})
        path = self.root / ".verrun/verrun.toml"
        settings = path.read_text()
        script = tomllib.loads(settings)["quality"]["checks"][0]["argv"][-1]
        path.write_text(settings.replace(json.dumps(script), json.dumps(script + "\nraise SystemExit(1)")))
        code, out, err = self.cli("check", "--json")
        self.assertEqual(code, 1, out + err)
        found = json.loads(out)
        self.assertFalse(found["passed"])
        self.assertEqual(found["checks"][0]["exit_code"], 1)
        self.assertEqual(found["verification_coverage"]["status"], "MISSING_EVIDENCE")
        self.assertIn(other, found["verification_coverage"]["required_reports"].values())
        self.assertIn("ContractTest.endpoints · contract missing", found["stopped"])
        self.assertIn(IT, found["stopped"])
        self.assertNotIn(other, found["stopped"])
        self.assertNotIn(UNIT, found["stopped"])
        code, out, err = self.cli("check")
        self.assertEqual(code, 1, out + err)
        self.assertLess(out.index("contract missing"), out.index("MISSING_EVIDENCE"))
        self.assertIn("1 failed · 1 skipped", out)
        self.assertIn("no report matched " + IT, out)
        self.assertNotIn("--review-checks", out)

    def test_three_module_build_reports_skips_when_every_report_is_present(self):
        def skipped(count):
            cases = "".join(f'<testcase name="case{i}"><skipped/></testcase>' for i in range(count))
            return (f'<testsuite name="Fixture" tests="{count + 1}" failures="0" errors="0" skipped="{count}">'
                    f'<testcase name="passed"/>{cases}</testsuite>')

        self.put("pom.xml", "<project><modules><module>app</module><module>lib</module>"
                 "<module>model</module></modules></project>")
        plugin = PLUGIN.format(phase="", config="")
        self.put("app/pom.xml", f"<project><build><plugins>{plugin}</plugins></build></project>")
        self.put("lib/pom.xml", "<project/>")
        self.put("model/pom.xml", "<project/>")
        for module in ("app", "lib"):
            self.put(module + "/src/test/java/OneTest.java", "class OneTest {}")
        groups = {"app-unit": "app/" + UNIT, "lib-unit": "lib/" + UNIT, "app-integration": "app/" + IT}
        self.settings(groups, {"app/" + UNIT: skipped(2), "lib/" + UNIT: REPORT, "app/" + IT: skipped(12)})
        path = self.root / ".verrun/verrun.toml"
        path.write_text(path.read_text().replace("[quality]", '[quality]\nmodules = ["app", "lib", "model"]')
                        .replace('prefixes = ["src/"]', 'prefixes = ["src/", "app/", "lib/", "model/"]'))
        code, out, err = self.cli("check", "--json")
        self.assertEqual(code, 1, out + err)
        found = json.loads(out)
        self.assertFalse(found["passed"])
        self.assertEqual(found["checks"][0]["exit_code"], 0)
        self.assertEqual(found["verification_coverage"]["status"], "MISSING_EVIDENCE")
        self.assertEqual(found["verification_coverage"]["required_reports"], groups)
        self.assertIn("14 skipped tests", found["stopped"])
        self.assertIn("2 in app-unit", found["stopped"])
        self.assertIn("12 in app-integration", found["stopped"])
        self.assertNotIn("lib", found["stopped"])
        self.assertNotIn("missing", found["stopped"].lower())
        code, out, err = self.cli("check")
        self.assertEqual(code, 1, out + err)
        self.assertEqual(out.count("14 skipped tests"), 1)
        self.assertNotIn("--review-checks", out)

    def test_skips_cannot_explain_away_a_missing_report(self):
        self.pom()
        skipped = REPORT.replace('skipped="0"', 'skipped="1"').replace(
            '<testcase name="t"/>', '<testcase name="t"><skipped/></testcase>')
        self.settings({"unit": UNIT, "integration": IT}, {UNIT: skipped})
        code, out, err = self.cli("check", "--json")
        self.assertEqual(code, 1, out + err)
        found = json.loads(out)
        self.assertEqual(found["verification_coverage"]["status"], "MISSING_EVIDENCE")
        self.assertIn(IT, found["stopped"])

    def test_missing_report_without_a_test_failure_still_suggests_reviewing_checks(self):
        self.pom()
        self.settings({"unit": UNIT, "integration": IT}, {UNIT: REPORT})
        code, out, err = self.cli("check")
        self.assertEqual(code, 1, out + err)
        self.assertIn("MISSING_EVIDENCE", out)
        self.assertIn("--review-checks", out)

    def test_missing_gradle_module_is_named_even_when_a_sibling_passes(self):
        self.put("settings.gradle.kts", 'include("inventory", "money")')
        for module in ("inventory", "money"):
            self.put(module + "/build.gradle.kts", "plugins { java }")
            self.put(module + "/src/test/java/OneTest.java", "class OneTest {}")
        unit = "inventory/" + GRADLE_UNIT
        self.settings({"inventory": unit}, {unit: REPORT})
        path = self.root / ".verrun/verrun.toml"
        path.write_text(path.read_text().replace('files = ["pom.xml", "build.gradle.kts"]',
                                                'files = ["settings.gradle.kts"]')
                        .replace('prefixes = ["src/"]', 'prefixes = ["src/", "inventory/", "money/"]'))
        code, out, err = self.cli("check", "--json")
        self.assertEqual(code, 1, out + err)
        self.assertIn("money/" + GRADLE_UNIT, json.loads(out)["stopped"])
        manifest = {p.relative_to(self.root).as_posix(): {"kind": "F"} for p in self.root.rglob("*.java")}
        manifest["settings.gradle.kts"] = {"kind": "F"}
        reports = {"inventory": unit, "money": "money/" + GRADLE_UNIT}
        options = {"checks": [{"name": "GRADLE", "reports": reports}]}
        self.assertIsNone(verification_coverage.task_coverage(
            self.root, options, manifest, {}, {"production_changed": True}))

    def test_a_custom_unit_task_cannot_substitute_for_integration_proof(self):
        for task in ("unitTest", "testDebugUnitTest", "smoke"):
            with self.subTest(task=task):
                pattern = f"build/test-results/{task}/TEST-*.xml"
                options = {"checks": [{"name": "CHECK", "reports": {"unit": pattern}}]}
                found = verification_coverage.Coverage(["Testcontainers dependency"], {"unit": pattern})
                self.assertTrue(verification_coverage.integration_requirements(found, options))
                self.assertIn("integration_reports", found.setup_problem(options["checks"]))
                registered = verification_coverage.Coverage(["Testcontainers dependency"])
                verification_coverage.integration_requirements(
                    registered, {**options, "integration_reports": [pattern]})
                self.assertIsNone(registered.setup_problem(options["checks"]))

    def test_gradle_custom_test_task_without_report_is_not_verified(self):
        self.put("build.gradle.kts", 'tasks.register<Test>("intTest")\n')
        self.settings({"unit": GRADLE_UNIT}, {GRADLE_UNIT: REPORT})
        code, out, err = self.cli("check", "--json")
        self.assertEqual(code, 1, out + err)
        found = json.loads(out)
        self.assertIn("intTest", found["stopped"])
        self.assertEqual(found["checks"], [])

    def test_gradle_integration_test_and_testcontainers_are_reported(self):
        self.put("build.gradle.kts", """tasks.register<Test>("integrationTest")
dependencies { testImplementation("org.testcontainers:junit-jupiter:1.20.6") }
""")
        self.settings({"unit": GRADLE_UNIT, "integration": GRADLE_IT}, {GRADLE_UNIT: REPORT, GRADLE_IT: REPORT})
        code, out, err = self.cli("check")
        self.assertEqual(code, 0, out + err)
        for part in (HEADING, "Gradle integrationTest", "Testcontainers dependency", "  VERIFIED"):
            self.assertIn(part, out)
        code, out, err = self.cli("init", "--review-checks", "--json")
        self.assertEqual(code, 0, out + err)
        coverage = json.loads(out)["verification_coverage"]
        self.assertIn("Gradle integrationTest", coverage["signals"])
        self.assertEqual(set(coverage["required_reports"].values()), {GRADLE_UNIT, GRADLE_IT})
        self.assertEqual(coverage["status"], "UNVERIFIED")

    def test_literal_false_configuration_overrides_the_maven_property(self):
        self.pom(props="<properties><skipITs>true</skipITs></properties>",
                 config="<configuration><skipITs>false</skipITs></configuration>")
        self.settings({"unit": UNIT, "integration": IT}, {UNIT: REPORT, IT: REPORT})
        code, out, err = self.cli("check")
        self.assertEqual(code, 0, out + err)
        self.assertIn("  VERIFIED", out)

    def test_review_keeps_custom_reports_after_a_task_is_removed(self):
        self.pom(plugin=False)
        self.assertEqual(self.cli("init", "--accept-proposal")[0], 0)
        path = self.root / ".verrun/verrun.toml"
        custom = "target/test-results/intTest/TEST-*.xml"
        path.write_text(path.read_text().replace(f'tests = "{UNIT}"', f'tests = "{UNIT}", integration = "{custom}"'))
        code, out, err = self.cli("init", "--review-checks", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertIn("would remove an accepted integration report group", json.loads(out)["reason"])

    def test_review_preserves_accepted_integration_reports_it_cannot_discover_today(self):
        self.pom(plugin=False)
        self.assertEqual(self.cli("init", "--accept-proposal")[0], 0)
        path = self.root / ".verrun/verrun.toml"
        accepted = path.read_text().replace(f'tests = "{UNIT}"', f'tests = "{UNIT}", integration = "{IT}"')
        path.write_text(accepted)
        code, out, err = self.cli("init", "--review-checks", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertIn("would remove an accepted integration report group", json.loads(out)["reason"])
        self.assertEqual(path.read_text(), accepted)

    def test_review_detects_skip_its_inherited_from_the_literal_reactor_parent(self):
        self.put("pom.xml", """<project><groupId>example</groupId><artifactId>parent</artifactId>
<version>1</version><modules><module>app</module></modules>
<properties><skipITs>true</skipITs></properties></project>""")
        parent = "<parent><groupId>example</groupId><artifactId>parent</artifactId><version>1</version></parent>"
        plugin = PLUGIN.format(phase="", config="")
        self.put("app/pom.xml", f"<project>{parent}<build><plugins>{plugin}</plugins></build></project>")
        self.put("app/src/test/java/AppTest.java", "class AppTest {}\n")
        self.settings({"unit": "app/" + UNIT, "integration": "app/" + IT}, {})
        code, out, err = self.cli("init", "--review-checks", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertIn("-DskipITs=false", json.loads(out)["reason"])

    def test_effective_skip_and_over_limit_metadata_stop_before_a_command(self):
        for values, expected in (
            ({"props": "<properties><skipITs>true</skipITs></properties>"}, "-DskipITs=false"),
            ({"config": "<configuration><skipITs>true</skipITs></configuration>"}, "skipITs"),
            ({"size": 131073}, "too long"),
        ):
            with self.subTest(values=values):
                self.pom(**values)
                self.settings({"unit": UNIT, "integration": IT}, {UNIT: REPORT, IT: REPORT})
                code, out, err = self.cli("check")
                self.assertEqual(code, 1, out + err)
                self.assertIn(expected, out)
                self.assertNotIn("[FIXTURE] Exit", out + err)
                code, out, err = self.cli("init", "--review-checks")
                self.assertEqual(code, 0, out + err)
                self.assertIn(expected, out)
