"""Migration configuration at the writer boundary and on the actual GREEN candidate."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, sha
from verrun.workflow_verification import Verification


DB = "app/src/main/resources/db"
ROOT = f"{DB}/changelog"
MASTER = f"{ROOT}/db.changelog-master.xml"
SQL = f"{ROOT}/migrations/002-add-refund-status.sql"
CHILD = SQL.removesuffix(".sql") + ".xml"
XML = '<databaseChangeLog xmlns="http://www.liquibase.org/xml/ns/dbchangelog"/>'
ALTER = "ALTER TABLE refunds ADD COLUMN status VARCHAR(32);\n"


class MigrationEvidence(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.flow = Verification()
        self.flow.root = Path(folder.name).resolve()
        self.options = {"checks": []}
        self.flow.cfg = {"quality": self.options}
        self.flow.task = {"implementation_files": [SQL]}
        self.manifest = {}
        self.flow.data = {"baseline": {"manifest": self.manifest}}
        self.flow.integration_coverage = Mock()
        self.flow.integration_coverage.return_value.setup_problem.return_value = None

    def track(self, path, text):
        target = self.flow.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
        self.manifest[path] = {"kind": "F", "sha256": sha(text.encode())}

    def assert_unregistered(self, path, *, content=ALTER):
        self.flow.task["implementation_files"] = [path]
        for stage in ("scope", "green"):
            with self.subTest(stage=stage, path=path), self.assertRaisesRegex(
                    Blocked, r"CONFIGURATION_REQUIRED: Liquibase.*quality\.migrations"):
                if stage == "scope":
                    self.flow.check_migration_setup()
                else:
                    self.flow.migration_gate({path: content})
        self.flow.integration_coverage.assert_not_called()

    def test_disconnected_refund_sql_without_registration_cannot_reach_writers(self):
        self.track(MASTER, XML)
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*002-add-refund-status.sql"):
            self.flow.check_migration_setup()
        self.flow.integration_coverage.assert_not_called()

    def test_disconnected_refund_sql_is_rechecked_on_the_actual_green_edits(self):
        self.track(MASTER, XML)
        self.flow.task["implementation_files"] = []
        self.flow.check_migration_setup()
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*002-add-refund-status.sql"):
            self.flow.migration_gate({SQL: ALTER})

    def test_generator_cannot_supply_a_disconnected_migration(self):
        flow = self.flow
        self.options.update(derived=[{"name": "EXPORT", "paths": [SQL]}], build_directories=[])
        source = "app/src/main/java/Refund.java"
        flow.task["implementation_files"] = [source]
        flow.data.update(edits={source: "class Refund {}"}, policy_hash="policy", approvals={})
        flow.data["baseline"]["commit"] = "parent"
        flow.integration_coverage.return_value = None
        flow.red_route = lambda: False
        flow.candidate_hash = lambda: "candidate"
        flow.make_snapshot = lambda folder, *args: folder.mkdir()
        flow.state = Mock(directory=flow.root)
        flow.quality = Mock()
        flow.quality.derive.return_value = ([], {SQL: ("EXPORT", ALTER)}, set())
        flow.quality.green.side_effect = AssertionError("Unregistered SQL reached a build")
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*002-add-refund-status.sql"):
            flow.quality_run("green")
        flow.quality.derive.assert_called_once()
        flow.quality.green.assert_not_called()
        self.assertNotIn(SQL, flow.data["edits"])

    def test_explicit_liquibase_registration_keeps_reachability_and_history_checks(self):
        self.track(MASTER, "<databaseChangeLog/>")
        self.options["migrations"] = [{"tool": "liquibase", "locations": [ROOT], "master": MASTER}]
        self.flow.check_migration_setup()
        self.flow.integration_coverage.assert_called_once_with({}, migration=True)
        with self.assertRaisesRegex(Blocked, "included by the master"):
            self.flow.migration_gate({SQL: ALTER})
        master = ('<databaseChangeLog><include file="migrations/002-add-refund-status.xml" '
                  'relativeToChangelogFile="true"/></databaseChangeLog>')
        child = ('<databaseChangeLog><changeSet author="app" id="2">'
                 '<sqlFile path="002-add-refund-status.sql" relativeToChangelogFile="true"/>'
                 '</changeSet></databaseChangeLog>')
        self.assertTrue(self.flow.migration_gate({MASTER: master, CHILD: child, SQL: ALTER}))
        self.track(SQL, ALTER)
        with self.assertRaisesRegex(Blocked, "historical migration"):
            self.flow.migration_gate({SQL: "SELECT 2;"})

    def test_migrations_subdirectory_is_specific_even_without_a_master(self):
        self.assert_unregistered(SQL)
        self.manifest[SQL] = {"kind": "M", "sha256": sha(b"")}
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*002-add-refund-status.sql"):
            self.flow.migration_gate({SQL: ""})

    def test_unapproved_xml_cannot_supply_the_changelog_evidence(self):
        self.track(MASTER, XML)
        (self.flow.root / MASTER).write_text("<other/>")
        self.flow.task["implementation_files"] = [f"{ROOT}/adjust.sql"]
        with self.assertRaisesRegex(Blocked, "Approved migration source changed"):
            self.flow.check_migration_setup()

    def test_other_modules_registration_cannot_cover_unreferenced_sql(self):
        self.options["migrations"] = [{"tool": "flyway", "locations": ["other/" + ROOT]}]
        self.track(f"{ROOT}/changes/base.xml", "<databaseChangeLog/>")
        self.assert_unregistered(f"{ROOT}/changes/refund.sql")

    def test_existing_sql_in_a_changelog_tree_is_checked_only_when_changed_or_planned(self):
        self.track(MASTER, XML)
        path = f"{ROOT}/adjust.sql"
        self.track(path, ALTER)
        self.assertFalse(self.flow.migration_gate({path: ALTER}))
        self.assert_unregistered(path, content="SELECT 1;")
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*adjust.sql"):
            self.flow.migration_gate({path: None})

    def test_sql_needs_local_evidence_outside_the_migrations_subdirectory(self):
        other = "billing/src/main/resources/db/changelog"
        self.track(MASTER, XML)
        self.track(f"{other}/mapping.xml", '<databaseChangeLog xmlns="urn:unrelated"/>')
        names = [f"{other}/lookup.sql", f"{DB}/queries/lookup.sql", f"{DB}/migration/notes.sql",
                 f"{DB}/changelog-old/migrations/backup.sql", "src/test/resources/db/changelog/migrations/setup.sql",
                 f"{other}/migrations-old/query.sql", "docs/changelog/migrations/notes.sql"]
        self.flow.task["implementation_files"] = names
        self.flow.check_migration_setup()
        self.assertFalse(self.flow.migration_gate({name: "SELECT 1;" for name in names}))
        self.track(f"{other}/mapping.xml", XML)
        self.assert_unregistered(names[0])

    def test_unregistered_yaml_master_with_two_sql_changes_cannot_be_verified(self):
        master = f"{ROOT}/master.yaml"
        old = "databaseChangeLog:\n  - include:\n      file: db/changelog/001-orders.sql\n"
        self.track(master, old)
        first, second = f"{ROOT}/002-reservations.sql", f"{ROOT}/003-note.sql"
        self.flow.task["implementation_files"] = [master, first, second]
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*only XML"):
            self.flow.check_migration_setup()
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*only XML"):
            self.flow.migration_gate({master: old + "  - include:\n      file: db/changelog/002-reservations.sql\n",
                                      first: ALTER, second: ALTER})
        self.flow.integration_coverage.assert_not_called()

    def test_yaml_in_approved_tree_flags_loose_sql_only_in_that_module(self):
        self.track(f"{ROOT}/master.yml", "\ufeff# app\n---\ndatabaseChangeLog: []\n")
        self.assert_unregistered(f"{ROOT}/new.sql")
        other = f"other/{ROOT}"
        self.track(f"{other}/master.yaml", "title: databaseChangeLog\n")
        self.assertFalse(self.flow.migration_gate({f"{other}/lookup.sql": "SELECT 1;"}))

    def test_new_yaml_changelog_and_formatted_sql_are_recognized_from_the_candidate(self):
        for name, text in (("changes.yaml", "databaseChangeLog: []\n"),
                           ("changes.json", '{"databaseChangeLog": []}'),
                           ("new.sql", "--liquibase formatted sql\n--changeset app:2\n" + ALTER)):
            with self.subTest(name=name), self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*Liquibase"):
                self.flow.migration_gate({f"{ROOT}/{name}": text})
        self.assertFalse(self.flow.migration_gate({f"{ROOT}/sample.sql": "SELECT 'liquibase formatted sql';"}))

    def test_unregistered_formatted_sql_cannot_lose_its_header_to_escape_inspection(self):
        path = f"{ROOT}/002-orders.sql"
        text = "--Liquibase formatted SQL\n--changeset app:2\n" + ALTER
        self.track(path, text)
        self.assertFalse(self.flow.migration_gate({path: text}))
        self.assert_unregistered(path, content=ALTER)

    def test_flyway_conventions_and_explicit_configuration_still_apply(self):
        folder = f"{DB}/migration"
        path = f"{folder}/V2__refund.sql"
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*Flyway"):
            self.flow.migration_gate({path: ALTER})
        self.options["migrations"] = [{"tool": "flyway", "locations": [folder]}]
        self.assertTrue(self.flow.migration_gate({path: ALTER}))
        with self.assertRaisesRegex(Blocked, "Invalid Flyway versioned migration"):
            self.flow.migration_gate({f"{folder}/notes.sql": ALTER})


if __name__ == "__main__":
    unittest.main()
