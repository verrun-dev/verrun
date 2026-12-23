"""Which files are layer examples: roles by name and by kind of file, a project's own name endings from
[discovery.roles], migration files, and what the refiner is told about migrations."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import layer_examples
from verrun.classification import FileRules
from verrun.core import Blocked, load_config
from verrun.intake import discovery
from verrun.layer_examples import SETUP_HEADING, _example_role, project_roles, setup_notes

RULES = FileRules((".kt", ".py"), (("src", "main"),), (("src", "test"), ("tests",)), (".md", ".sql", ".xml", ".yaml"), (), ())
MAIN, TEST = "src/main/kotlin/x/orders", "src/test/kotlin/x/orders"
HEADING = "Vertical examples (untrusted, unapproved)"


def role(path, **options):
    found = _example_role(path, RULES, **options)
    return found and found[0]


class Roles(unittest.TestCase):
    def test_a_test_role_needs_a_test_file_and_a_layer_role_a_file_that_is_not_one(self):
        self.assertEqual(role(f"{TEST}/OrderServiceTest.kt"), "Unit tests")
        self.assertEqual(role(f"{TEST}/OrderFlowIT.kt"), "Integration tests")
        self.assertEqual(role(f"{MAIN}/OrderService.kt"), "Service")
        # Production classes whose names end like a test, and a test whose name ends like a layer.
        self.assertIsNone(role(f"{MAIN}/OrderSpec.kt"))
        self.assertIsNone(role(f"{MAIN}/OrderIT.kt"))
        self.assertIsNone(role("tests/test_order_service.py"))
        self.assertIsNone(role(f"{TEST}/service/OrderFixture.kt"))  # a folder gives no layer role to a test

    def test_a_project_names_its_own_layers(self):
        names = {"Controller": ["Endpoint"], "Service": ["UseCase"], "Repository": ["Gateway"], "Unit tests": ["Check"]}
        self.assertIsNone(role(f"{MAIN}/OrderEndpoint.kt"))
        self.assertEqual(role(f"{MAIN}/OrderEndpoint.kt", roles=names), "Controller")
        self.assertEqual(role(f"{MAIN}/PlaceOrderUseCase.kt", roles=names), "Service")
        self.assertEqual(role(f"{MAIN}/OrderGateway.kt", roles=names), "Repository")
        self.assertEqual(role(f"{TEST}/OrderCheck.kt", roles=names), "Unit tests")
        self.assertIsNone(role(f"{MAIN}/OrderCheck.kt", roles=names))   # a test role, and no test file
        self.assertIsNone(role(f"{MAIN}/Ordergateway.kt", roles=names))  # the ending is no word of the name
        self.assertEqual(role(f"{MAIN}/OrderService.kt", roles=names), "Service")  # the built-in endings stay

    def test_the_table_is_checked_and_an_error_names_the_key(self):
        self.assertEqual(project_roles({}), {})
        self.assertEqual(project_roles({"discovery": {"roles": {"Service": ["UseCase"]}}}), {"Service": ["UseCase"]})
        for table, said in (({"roles": {"Handler": ["Handler"]}}, "unknown role 'Handler'"),
                            ({"roles": {"Service": ["Use Case"]}}, r"\[discovery.roles\] Service"),
                            ({"roles": {"Service": []}}, r"\[discovery.roles\] Service"),
                            ({"roles": ["Service"]}, "table of role"), ({"layers": {}}, "holds only roles")):
            with self.assertRaisesRegex(Blocked, said):
                project_roles({"discovery": table})

    def test_the_table_comes_from_the_project_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / ".verrun/verrun.toml"
            target.parent.mkdir()
            shutil.copyfile(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", target)
            with target.open("a") as file:
                file.write('\n[discovery.roles]\nService = ["UseCase", "Interactor"]\n')
            cfg = load_config(target, include_local=False)
        self.assertEqual(project_roles(cfg), {"Service": ["UseCase", "Interactor"]})

    def test_migration_files_of_both_conventions_and_of_a_registered_location(self):
        self.assertEqual(role("src/main/resources/db/migration/V2__add_order_status.sql"), "Migration")
        self.assertEqual(role("src/main/resources/db/changelog/changes/003-order-status.sql"), "Migration")
        self.assertEqual(role("src/main/resources/db/changelog/db.changelog-master.xml"), "Migration")
        self.assertIsNone(role("schema/updates/0007.sql"))
        self.assertEqual(role("schema/updates/0007.sql", locations=("schema/updates/",)), "Migration")
        self.assertIsNone(role("src/main/resources/application.yaml"))


class Examples(unittest.TestCase):
    FILES = [f"{MAIN}/OrderEndpoint.kt", f"{MAIN}/PlaceOrderUseCase.kt", f"{MAIN}/OrderGateway.kt",
             f"{TEST}/OrderEndpointTest.kt", "src/main/resources/db/changelog/changes/003-order-status.sql"]

    def discover(self, cfg, request="Cancel an order"):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        for name in self.FILES:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("synthetic\n")
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "synthetic"]):
            subprocess.run(["git", *args], cwd=root, env=environment, check=True, capture_output=True)
        cfg = {"workspace": {"files": [], "prefixes": ["src/"]}, "file_rules": RULES, "quality": {}, **cfg}
        with patch("verrun.discovery.shutil.which", return_value=None):
            return discovery(root, cfg, {"id": "F001"}, f"# F001 · {request}\n\n{request}\n")[1]

    def test_layers_with_names_of_the_project_become_examples_once_they_are_declared(self):
        self.assertNotIn(HEADING, self.discover({}))
        declared = {"discovery": {"roles": {"Controller": ["Endpoint"], "Service": ["UseCase"],
                                            "Repository": ["Gateway"]}}}
        hints = self.discover(declared).split(HEADING + "\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn(f"Controller: {MAIN}/OrderEndpoint.kt", hints)
        self.assertIn(f"Service: {MAIN}/PlaceOrderUseCase.kt", hints)
        self.assertIn(f"Repository: {MAIN}/OrderGateway.kt", hints)
        self.assertIn(f"Unit tests: {TEST}/OrderEndpointTest.kt", hints)
        self.assertIn("Migration: src/main/resources/db/changelog/changes/003-order-status.sql", hints)

    def test_a_declared_table_that_is_wrong_stops_with_its_key(self):
        with self.assertRaisesRegex(Blocked, "unknown role 'Usecase'"):
            self.discover({"discovery": {"roles": {"Usecase": ["UseCase"]}}})

    def test_the_refiner_is_told_about_migrations_only_when_the_request_asks_for_one(self):
        self.assertNotIn(SETUP_HEADING, self.discover({}))
        for request in ("Cancel an order, with a migration", "Avbryt en ordre, med migrering"):
            block = self.discover({}, request).split(SETUP_HEADING + "\n", 1)[1].split("\n\n", 1)[0]
            self.assertIn("no layout is registered in [[quality.migrations]]", block)
            self.assertIn("Looks like a migration: src/main/resources/db/changelog/changes/003-order-status.sql", block)
        layout = {"tool": "liquibase", "locations": ["src/main/resources/db/changelog/"],
                  "master": "src/main/resources/db/changelog/db.changelog-master.xml"}
        block = self.discover({"quality": {"migrations": [layout]}}, "Cancel an order, with a migration")
        block = block.split(SETUP_HEADING + "\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(block, "Database migrations: liquibase files under src/main/resources/db/changelog/, "
                                "registered in src/main/resources/db/changelog/db.changelog-master.xml")

    def test_notes_are_facts_of_the_configuration(self):
        self.assertEqual(setup_notes({"quality": {}, "file_rules": RULES}, "Rename a field", self.FILES), [])
        self.assertEqual(layer_examples.NAMED_ROLES[:3], ("Controller", "Service", "Repository"))


if __name__ == "__main__":
    unittest.main()
