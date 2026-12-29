"""JVM evidence must cover the declared reactor and the relevant migration consumers."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import verification_coverage as coverage
from verrun.kernel.config_primitives import validate_module_layout
from verrun.technologies._pom import SUREFIRE, FAILSAFE


class ReactorEvidence(unittest.TestCase):
    def test_flat_modules_with_test_sources_each_need_a_report(self):
        poms = {"pom.xml": "<project><packaging>pom</packaging><modules><module>domain</module>"
                "<module>api</module><module>plain</module></modules></project>",
                "domain/pom.xml": "<project/>", "api/pom.xml": "<project/>", "plain/pom.xml": "<project/>"}
        names = set(poms) | {"domain/src/test/java/BusinessTest.java", "api/src/test/kotlin/WebTest.kt",
                             "plain/src/main/java/Plain.java", "plain/src/test/resources/data.json"}
        found = coverage.repository(None, names, read=poms.get)
        reports = {"domain": "domain/" + SUREFIRE}
        self.assertIn("api/" + SUREFIRE, found.setup_problem([{"reports": reports}]) or "")
        reports["api"] = "api/" + SUREFIRE
        self.assertIsNone(found.setup_problem([{"reports": reports}]))
        self.assertEqual(set(found.required.values()), set(reports.values()))

    def test_single_module_does_not_mandate_an_extra_group(self):
        found = coverage.repository(None, {"pom.xml", "src/test/java/T.java"}, read=lambda _: "<project/>")
        self.assertFalse(found.required)


class MigrationEvidence(unittest.TestCase):
    def options(self, target, pattern=FAILSAFE):
        deps = {"data": [], "service": ["data"], "app": ["service"], "shipping": []}
        reports = {"unit": "data/" + SUREFIRE, "it": target + "/" + pattern}
        rows = [{"path": name, "depends_on": edges} for name, edges in deps.items()]
        rows[0]["unit_reports"] = [reports["unit"]]
        next(row for row in rows if row["path"] == target)["integration_reports"] = [reports["it"]]
        options = {"checks": [{"name": "test", "reports": reports}], "module_layout": rows,
                   "build_directories": ["target"],
                   "migrations": [{"tool": "flyway", "locations": [m + "/db" for m in deps]}]}
        validate_module_layout(options)
        return options

    def check(self, options, modules, *, planned=False):
        paths = [name + "/db/V2__price.sql" for name in modules]
        edits = {} if planned else dict.fromkeys(paths, "select 1;")
        found = coverage.task_coverage(None, options, {}, edits, {"implementation_files": paths}, migration=True)
        return found.setup_problem(options["checks"])

    def test_own_direct_or_transitive_consumer_may_supply_integration_tests(self):
        for target in ("data", "service", "app"):
            for planned in (True, False):
                with self.subTest(target=target, planned=planned):
                    self.assertIsNone(self.check(self.options(target), ["data"], planned=planned))

    def test_custom_module_group_counts_when_explicitly_configured(self):
        self.assertIsNone(self.check(self.options("app", "custom/TEST-*.xml"), ["data"]))

    def test_unrelated_module_cannot_verify_a_migration(self):
        for planned in (True, False):
            self.assertIn("data", self.check(self.options("shipping"), ["data"], planned=planned) or "")

    def test_shared_dependency_cannot_verify_a_consumer(self):
        self.assertIn("app", self.check(self.options("data"), ["app"]) or "")

    def test_each_changed_module_needs_evidence(self):
        self.assertIn("shipping", self.check(self.options("app"), ["data", "shipping"]) or "")

    def test_root_report_explains_how_to_identify_the_owner(self):
        options = self.options("app")
        del options["module_layout"][2]["integration_reports"]
        report = "target/db-tests/TEST-*.xml"
        options["checks"][0]["reports"]["it"] = report
        options["integration_reports"] = [report]
        self.assertIn("data/", self.check(options, ["data"]) or "")

    def test_unit_group_cannot_be_relabelled_as_integration(self):
        options = self.options("shipping")
        options["integration_reports"] = ["data/" + SUREFIRE]
        self.assertIn("unit", self.check(options, ["data"]) or "")
        found = coverage.Coverage()
        self.assertTrue(coverage.integration_requirements(found, options))
        self.assertIn("unit", found.setup_problem(options["checks"]) or "")
