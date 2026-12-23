"""Migration and integration gates through GREEN with a permit and synthetic reports."""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_execution import BuildExecution, BuildPermit, OPERATIONS, setup_digest
from verrun.core import Blocked, State, load_config, read_manifest, selected, sha
from verrun.providers import ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow

HISTORY = "db/V1__history.sql"
NEW = "db/V2__next.sql"
REPORT = "build/test-results/integrationTest/TEST-Fixture.xml"
MASTER = "db/master.xml"
CHANGELOG = '<databaseChangeLog>{}</databaseChangeLog>'
INCLUDE = '<include file="{}" relativeToChangelogFile="true"/>'
CHANGE = '<changeSet id="1" author="fixture"{}><sql>{}</sql></changeSet>'


class Execution(BuildExecution):
    mode, isolated = "isolated", True

    def __init__(self):
        super().__init__()
        self.runs = []
        self.result = (0, "")
        self.report = '<testsuite name="IT" tests="1" failures="0" errors="0"><testcase name="runs"/></testsuite>'

    def runtime_identity(self, quality, cwd):
        return None

    def run(self, argv, cwd, *, label, **kwargs):
        self.runs.append((cwd.name, label))
        if label.startswith("DIFF-"):
            return ProcessResult(argv, 0, 0, "", "")
        if self.report is not None or cwd.name != "candidate":
            target = cwd / REPORT
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.report or '<testsuite name="IT" tests="1" failures="0" errors="0"><testcase name="runs"/></testsuite>')
        code, output = self.result if cwd.name == "candidate" else (0, "")
        return ProcessResult(argv, code, 0, "", output)


class DatabaseVerification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml",
                               include_local=False)
        self.cfg["quality"].update(migrations=[{"tool": "flyway", "locations": ["db"]}],
                                   integration_reports=[REPORT.replace("Fixture", "*")],
                                   checks=[{"name": "IT", "argv": ["fixture"], "reports": {"it": REPORT.replace("Fixture", "*")}}])
        self.task = {"id": "C3", "directory": ".verrun/local/C3", "test_files": [], "implementation_files": [HISTORY, NEW],
                     "verification": "green", "production_changed": True}
        self.put(HISTORY, "CREATE TABLE old_table (id int);\n")
        self.enterContext(patch("verrun.quality.java_runtimes", return_value={}))
        self.enterContext(patch("verrun.quality.run_process", side_effect=AssertionError("unexpected process")))

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def start(self, edits, *, risk="standard"):
        fingerprint, manifest = read_manifest(self.root, [p.relative_to(self.root).as_posix()
                                                          for p in self.root.rglob("*") if p.is_file()])
        base = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.enterContext(patch("verrun.workflow.identity", return_value=base))
        self.execution = Execution()
        permit = BuildPermit(self.root, "C3", setup_digest(self.cfg), "test", execution_mode="isolated")
        quality = Quality(self.cfg, root=self.root, task_id="C3", permit=permit, execution=self.execution,
                          require_permit=True)
        flow = self.flow = Workflow(self.root, self.cfg, self.task, State(self.root / ".verrun/local/C3", self.task),
                                    None, quality)
        flow.auto = True
        flow.data.update(stage="GREEN_VERIFICATION", baseline=base, policy_hash=flow.policy_hash(), edits=edits,
                         refinement={"risk": risk}, task_hash="c3")
        flow.state.save()
        flow.diff_text = Mock(return_value="synthetic candidate diff")
        flow.correction = Mock(side_effect=AssertionError("unexpected model correction"))
        return flow

    def green(self):
        self.flow.implement("GREEN_VERIFICATION")

    def test_historical_migration_cannot_be_modified(self):
        self.start({HISTORY: "CREATE TABLE changed (id int);\n", NEW: "SELECT 1;\n"})
        with self.assertRaisesRegex(Blocked, "historical"):
            self.green()
        self.assertEqual(self.execution.runs, [])

    def test_missing_it_report_is_an_owner_stop(self):
        self.start({NEW: "CREATE TABLE next_table (id int);\n"})
        self.execution.report = None
        with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
            self.green()
        self.assertNotIn("verified_candidate", self.flow.data)

    def test_delete_is_refused_against_approved_manifest(self):
        self.start({HISTORY: None, NEW: "SELECT 1;"})
        with self.assertRaisesRegex(Blocked, "historical"):
            self.green()
        self.assertFalse(self.execution.runs)

    def test_flyway_discovers_valid_migration_and_green_proves_it_ran(self):
        self.start({NEW: "-- DROP old_table\n/* ' TRUNCATE old_table */ SELECT 'DROP';\n"})
        self.green()
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW")
        self.assertEqual(self.flow.data["verified_candidate"], self.flow.candidate_hash())
        proof = self.flow.data["gates"][-1]
        self.assertEqual(proof["integration_status"], "VERIFIED")
        self.assertTrue((self.flow.state.directory / proof["evidence"] / "IT-it.digests.json").is_file())
        self.assertIn("INTEGRATION-EVIDENCE", self.flow.quality_summary())

    def test_flyway_duplicate_canonical_version_across_locations(self):
        self.cfg["quality"]["migrations"][0]["locations"].append("other")
        self.start({"other/V01_0__collision.sql": "SELECT 1;"})
        with self.assertRaisesRegex(Blocked, "Duplicate Flyway version"):
            self.green()

    def test_registered_paths_are_in_inventory_and_green_still_needs_permit(self):
        self.assertTrue(selected(self.cfg, HISTORY))
        self.assertFalse(selected(self.cfg, "db-alternate/V1__unregistered.sql"))
        flow = self.start({NEW: "SELECT 1;"})
        flow.quality.permit = replace(flow.quality.permit, allowed_operations=OPERATIONS - {"check"})
        with self.assertRaisesRegex(Blocked, "does not cover check"):
            self.green()
        self.assertNotIn(("candidate", "IT"), self.execution.runs)

    def liquibase(self):
        self.cfg["quality"]["migrations"] = [{"tool": "liquibase", "locations": ["db"], "master": MASTER}]
        self.put(MASTER, CHANGELOG.format(INCLUDE.format("history.xml")))
        self.put("db/history.xml", CHANGELOG.format(CHANGE.format("", "SELECT 1;")))

    def test_liquibase_requires_master_inclusion(self):
        self.liquibase()
        self.start({"db/next.xml": CHANGELOG.format(CHANGE.format("", "SELECT 2;"))})
        with self.assertRaisesRegex(Blocked, "included by the master"):
            self.green()

    def test_liquibase_distinguishes_physical_files_and_resolves_nested_includes(self):
        self.liquibase()
        manifest = CHANGELOG.format(INCLUDE.format("history.xml") + INCLUDE.format("new/chain.xml"))
        self.start({MASTER: manifest, "db/new/chain.xml": CHANGELOG.format(INCLUDE.format("next.xml")),
                    "db/new/next.xml": CHANGELOG.format(CHANGE.format("", "CREATE TABLE next_table (id int);"))})
        self.green()
        self.assertEqual(self.flow.data["gates"][-1]["integration_status"], "VERIFIED")

    def test_liquibase_rejects_duplicate_logical_identity(self):
        self.liquibase()
        manifest = CHANGELOG.format(INCLUDE.format("history.xml") + INCLUDE.format("next.xml"))
        self.start({MASTER: manifest, "db/next.xml": CHANGELOG.format(
            CHANGE.format(' logicalFilePath="db/history.xml"', "SELECT 2;"))})
        with self.assertRaisesRegex(Blocked, "Duplicate Liquibase changeSet"):
            self.green()

    def test_liquibase_rejects_traversal_and_historical_master_reordering(self):
        self.liquibase()
        edits = {"db/next.xml": CHANGELOG.format(CHANGE.format("", "SELECT 2;"))}
        self.start({**edits, MASTER: CHANGELOG.format(INCLUDE.format("../outside.xml"))})
        with self.assertRaisesRegex(Blocked, "Invalid repository path"):
            self.green()
        self.flow.data["edits"][MASTER] = CHANGELOG.format(INCLUDE.format("next.xml") + INCLUDE.format("history.xml"))
        with self.assertRaisesRegex(Blocked, "historical Liquibase master"):
            self.green()

    def test_effective_destructive_sql_requires_deep_and_exact_owner_consent(self):
        self.liquibase()
        manifest = CHANGELOG.format(INCLUDE.format("history.xml") + INCLUDE.format("next.xml"))
        migration = CHANGELOG.format('<changeSet id="2" author="fixture">'
                                     '<sqlFile path="next.sql" relativeToChangelogFile="true"/></changeSet>')
        flow = self.start({MASTER: manifest, "db/next.xml": migration, "db/next.sql": "DROP TABLE historical;"})
        with self.assertRaisesRegex(Blocked, "approved deep task"):
            self.green()
        flow.data["refinement"]["risk"] = "deep"
        with self.assertRaisesRegex(Blocked, "explicit owner consent"):
            self.green()
        self.assertEqual(self.execution.runs, [])
        flow.has_approval = Mock(return_value=True)
        flow.confirm_destructive_migration = Mock(return_value=True)
        self.green()
        binding, _ = flow.confirm_destructive_migration.call_args.args
        self.assertEqual(set(binding["files"]), {MASTER, "db/next.xml", "db/next.sql"})
        self.assertEqual(binding["destructive"], ["db/next.sql"])
        flow.data["edits"]["db/next.sql"] = "TRUNCATE TABLE historical;"
        flow.confirm_destructive_migration.return_value = False
        runs = list(self.execution.runs)
        with self.assertRaisesRegex(Blocked, "declined"):
            flow.quality_run("green")
        self.assertEqual(self.execution.runs, runs)
        self.assertNotEqual(flow.confirm_destructive_migration.call_args.args[0]["files"], binding["files"])

    def existing_script(self, *, used_before=False, repeat=True):
        self.liquibase()
        self.put("db/rebuild.sql", "DROP TABLE historical;\n")
        operation = '<sqlFile path="rebuild.sql" relativeToChangelogFile="true"/>'
        if used_before:
            self.put("db/history.xml", CHANGELOG.format(
                f'<changeSet id="1" author="fixture">{operation}</changeSet>'))
        new = operation if repeat else "<sql>ALTER TABLE orders ADD COLUMN status int;</sql>"
        return self.start({MASTER: CHANGELOG.format(INCLUDE.format("history.xml") + INCLUDE.format("next.xml")),
                           "db/next.xml": CHANGELOG.format(f'<changeSet id="2" author="fixture">{new}</changeSet>')})

    def test_new_changeset_using_existing_destructive_script_requires_consent_to_the_sql(self):
        flow = self.existing_script()
        with self.assertRaisesRegex(Blocked, "approved deep task"):
            self.green()
        flow.data["refinement"]["risk"] = "deep"
        with self.assertRaisesRegex(Blocked, "explicit owner consent"):
            self.green()
        self.assertFalse(self.execution.runs)
        flow.has_approval = Mock(return_value=True)
        flow.confirm_destructive_migration = Mock(return_value=True)
        self.green()
        binding, shown = flow.confirm_destructive_migration.call_args.args
        self.assertIn("db/rebuild.sql", shown)
        self.assertIn("DROP TABLE historical;", shown)
        self.assertEqual(binding["destructive"], ["db/rebuild.sql"])
        self.assertEqual(binding["files"]["db/rebuild.sql"], sha(b"DROP TABLE historical;\n"))
        self.assertNotIn("db/rebuild.sql", flow.data["edits"])
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")

    def test_repeat_of_historical_script_is_a_new_destructive_operation(self):
        self.existing_script(used_before=True)
        with self.assertRaisesRegex(Blocked, "approved deep task"):
            self.green()
        self.assertFalse(self.execution.runs)

    def test_existing_script_changed_during_confirmation_cannot_be_approved(self):
        flow = self.existing_script()
        flow.data["refinement"]["risk"] = "deep"
        flow.has_approval = Mock(return_value=True)

        def confirm(binding, shown):
            self.put("db/rebuild.sql", "DROP TABLE other;\n")
            return True

        flow.confirm_destructive_migration = confirm
        with self.assertRaisesRegex(Blocked, "Approved migration source changed"):
            self.green()
        self.assertNotIn("destructive_migration_approval", flow.data)
        self.assertFalse(self.execution.runs)

    def test_historical_destructive_script_does_not_block_an_additive_changeset(self):
        flow = self.existing_script(used_before=True, repeat=False)
        self.green()
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        self.assertNotIn("destructive_migration_approval", flow.data)

    def test_docker_failure_stops_before_baseline_and_model_retry(self):
        self.start({NEW: "SELECT 1;"})
        self.execution.report = None
        self.execution.result = (1, "Could not find a valid Docker environment. Please see logs.")
        with self.assertRaisesRegex(Blocked, "ENVIRONMENT_FAILURE"):
            self.green()
        self.assertNotIn("verified_candidate", self.flow.data)
        self.assertNotIn(("source", "IT-BASELINE"), self.execution.runs)

    def test_unconfigured_required_report_stops_without_build(self):
        self.cfg["quality"]["checks"][0].pop("reports")
        self.start({NEW: "SELECT 1;"})
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED"):
            self.green()
        self.assertFalse(self.execution.runs)

    def test_candidate_cannot_remove_discovered_maven_report_obligation(self):
        self.cfg["quality"].pop("integration_reports")
        self.cfg["quality"].pop("migrations")
        self.put("src/test/java/ExampleTest.java", "class ExampleTest {}")
        self.put("pom.xml", """<project><build><plugins><plugin>
  <artifactId>maven-failsafe-plugin</artifactId>
  <executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals></execution></executions>
</plugin></plugins></build></project>""")
        self.start({"pom.xml": "<project/>"})
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*target/failsafe-reports"):
            self.green()
        self.assertFalse(self.execution.runs)

    def test_empty_skipped_failed_and_erroring_reports_never_verify(self):
        self.start({NEW: "SELECT 1;"})
        for outcome in ("empty", "skipped", "failure", "error"):
            with self.subTest(outcome=outcome):
                case = "" if outcome == "empty" else f'<testcase name="runs"><{outcome}/></testcase>'
                self.execution.report = (f'<testsuite name="IT" tests="{int(bool(case))}" '
                                         f'failures="{int(outcome == "failure")}" errors="{int(outcome == "error")}">'
                                         f'{case}</testsuite>')
                with self.assertRaisesRegex(Blocked, "MISSING_EVIDENCE"):
                    self.green()
                self.assertNotIn("verified_candidate", self.flow.data)


if __name__ == "__main__":
    unittest.main()
