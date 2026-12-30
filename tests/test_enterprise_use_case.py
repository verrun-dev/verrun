"""Synthetic enterprise scenarios through intake, writer validation and GREEN."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_execution import BuildPermit, setup_digest
from verrun.core import Blocked, State, git_read, identity, load_config, sha
from verrun.discovery import discovery
from verrun.intake import HEADINGS, validate_refinement
from verrun.quality import Quality
from verrun.workflow import Rejected, Workflow

JAVA = "src/main/java/example/orders"
CONTROLLER = f"{JAVA}/OrderController.java"
SERVICE = f"{JAVA}/OrderService.java"
REPOSITORY = f"{JAVA}/OrderRepository.java"
DTO = f"{JAVA}/OrderDto.java"
SECURITY = f"{JAVA}/OrderSecurityConfig.java"
UNIT_TEST = "src/test/java/example/orders/OrderServiceTest.java"
IT_TEST = "src/test/java/example/orders/OrderCheckoutIT.java"
CONTRACT = "src/main/resources/orders-openapi.yaml"
SCHEMA = "src/main/resources/models/order.yaml"
MIGRATIONS = "src/main/resources/db/migration"
HISTORY = f"{MIGRATIONS}/V1__create_orders.sql"
NEXT = f"{MIGRATIONS}/V2__add_order_status.sql"
MASTER = f"{MIGRATIONS}/master.xml"
MAVEN_UNIT = "target/surefire-reports/TEST-*.xml"
MAVEN_IT = "target/failsafe-reports/TEST-*.xml"
GRADLE_UNIT = "build/test-results/test/TEST-*.xml"
GRADLE_IT = "build/test-results/integrationTest/TEST-*.xml"
OPERATION = "      operationId: getOrder\n"
NEW_OPERATION = "      operationId: fetchOrder\n"
OPENAPI = """openapi: 3.1.0
info: {title: Orders, version: '1'}
paths:
  /orders/{id}:
    get:
""" + OPERATION + """      responses:
        '200':
          description: Found
          content:
            application/json:
              schema:
                $ref: 'models/order.yaml#/Order'
        '404':
          description: Missing
"""
POM = """<project>
  <groupId>example</groupId><artifactId>orders</artifactId><version>1</version>
  <build><plugins><plugin>
    <artifactId>maven-failsafe-plugin</artifactId>
    <executions><execution><goals><goal>integration-test</goal><goal>verify</goal></goals></execution></executions>
  </plugin></plugins></build>
</project>
"""
GRADLE = 'tasks.register<Test>("integrationTest")\n'
FIXTURES = {
    CONTROLLER: 'class OrderController { OrderService orders; }\n',
    SERVICE: 'class OrderService { OrderRepository repository; }\n',
    REPOSITORY: 'interface OrderRepository { OrderDto find(long id); }\n',
    DTO: 'record OrderDto(long id) {}\n',
    SECURITY: 'class OrderSecurityConfig { String reader = "orders:read"; }\n',
    UNIT_TEST: 'class OrderServiceTest { void findsOrdersById() {} }\n',
    IT_TEST: 'class OrderCheckoutIT { void persistsAnOrder() {} }\n',
    CONTRACT: OPENAPI,
    SCHEMA: 'Order: {type: object}\n',
}
CONFIG = """
schema_version = 2
project = "synthetic-orders"
[workspace]
files = ["pom.xml", "build.gradle.kts", "CHANGELOG.md"]
prefixes = ["src/", "billing/"]
[classification]
source_extensions = [".java", ".py", ".sql", ".xml", ".kts", ".yaml"]
production_directories = ["src/main", "billing/src/main"]
production_files = ["pom.xml", "build.gradle.kts"]
test_directories = ["src/test"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md"]
documentation_directories = []
[quality]
diff = ["git", "diff", "--check"]
build_directories = ["build", "target"]
[quality.red]
argv = ["python3", "-B", "{engine_unittest_junit}", "--output", "build/red.xml", "{test_file}"]
reports = "build/red.xml"
failure_types = ["AssertionError"]
selector_kind = "file_path"
"""


def junit(owner, method, *, skipped=False):
    suite = ET.Element("testsuite", name=owner, tests="1", failures="0", errors="0", skipped=str(int(skipped)))
    case = ET.SubElement(suite, "testcase", classname=owner, name=method)
    if skipped:
        ET.SubElement(case, "skipped", message="database unavailable")
    return ET.tostring(suite, encoding="unicode")


def hunk(path, before, after):
    return {"path": path, "before": before, "after": after}


class EnterpriseUseCases(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="verrun-enterprise-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.dict(os.environ, {"VERRUN_TECHNOLOGIES": ""}))
        self.git("init", "-q", "--template=")
        # The fixtures have an index but no commits. Only the Git history boundary is synthetic.
        self.enterContext(patch("verrun.core.git_read", self.git_without_history))
        self.enterContext(patch("verrun.discovery.git_read", self.git_without_history))
        # The search tool of this machine is no part of these tests: with rg installed discovery would start it.
        self.enterContext(patch("verrun.discovery.shutil.which", return_value=None))
        self.task = {"id": "F401", "kind": "feature"}
        self.runs = 0

    def git(self, *args):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.root, env=env,
                       check=True, capture_output=True)

    def git_without_history(self, root, *args):
        self.assertEqual(root, self.root)
        if args == ("rev-parse", "HEAD"):
            return b"a" * 40 + b"\n"
        if args[0] in {"log", "diff"}:
            return b""
        return git_read(root, *args)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def track(self, files):
        for name, text in files.items():
            self.put(name, text)
        self.git("add", "--", *files)

    def configure(self, *, tool="maven", authority="authoritative_editable", migrations=None,
                  report="passing", configure_it=True, generate=False):
        unit, integration = (GRADLE_UNIT, GRADLE_IT) if tool == "gradle" else (MAVEN_UNIT, MAVEN_IT)
        outputs = {unit: junit("example.orders.OrderServiceTest", "findsOrdersById")}
        if tool and report in {"passing", "skipped"}:
            outputs[integration] = junit("example.orders.OrderCheckoutIT", "persistsAnOrder",
                                         skipped=report == "skipped")
        script = ["from pathlib import Path"]
        for pattern, contents in outputs.items():
            name = pattern.replace("*", "Orders")
            script.extend([f"Path({name!r}).parent.mkdir(parents=True, exist_ok=True)",
                           f"Path({name!r}).write_text({contents!r}, encoding='utf-8')"])
        if report == "docker":
            script.append("raise SystemExit('Could not find a valid Docker environment')")
        command = json.dumps(["python3", "-B", "-c", "\n".join(script)])
        groups = f'unit = "{unit}"'
        if tool and configure_it:
            groups += f', integration = "{integration}"'
        settings = CONFIG + f"""
[[quality.checks]]
name = "ORDERS"
argv = {command}
reports = {{ {groups} }}
"""
        if migrations:
            settings += f"""
[[quality.migrations]]
tool = "{migrations}"
locations = ["{MIGRATIONS}"]
"""
            if migrations == "liquibase":
                settings += f'master = "{MASTER}"\n'
        if generate:
            settings += f"""
[[quality.derived]]
name = "EXPORT"
argv = ["python3", "-B", "src/main/export_contract.py"]
paths = ["{CONTRACT}"]
"""
        settings += f"""
[contracts.openapi]
"{CONTRACT}" = "{authority}"
"""
        self.put(".verrun/verrun.toml", settings)
        return load_config(self.root / ".verrun/verrun.toml", include_local=False)

    def discover(self, cfg):
        _, evidence = discovery(self.root, cfg, self.task, "Add order cancellation")
        return evidence

    def refine(self, cfg, files, *, reads=(), risk="low"):
        spec = "# F401 Add order cancellation\n" + "\n".join(f"## {heading}" for heading in HEADINGS)
        detail = {"outcome": "ready", "title": "Add order cancellation", "risk": risk,
                  "pipeline": "standard" if risk != "low" else "fast", "verification": "green",
                  "red_suite": None, "findings": [], "paths": list(reads), "test_files": [],
                  "implementation_files": list(files)}
        return validate_refinement(self.root, cfg, self.task, detail, spec)

    def workflow(self, cfg, files, *, reads=(), risk="low"):
        detail = self.refine(cfg, files, reads=reads, risk=risk)
        self.runs += 1
        task = {**self.task, "directory": f".verrun/local/F401-{self.runs}"}
        state = State(self.root / task["directory"], task)
        state.data.update(stage="GREEN_VERIFICATION", refinement=detail)
        permit = BuildPermit(self.root, self.task["id"], setup_digest(cfg), "synthetic-run")
        quality = Quality(cfg, root=self.root, task_id=self.task["id"], permit=permit, require_permit=True)
        flow = Workflow(self.root, cfg, task, state, None, quality)
        flow.data.update(baseline=identity(self.root, cfg), policy_hash=flow.policy_hash(), task_hash=sha(b"F401"))
        state.save()
        return flow

    def deliver(self, flow, *changes):
        binding = {**flow.binding(), "stage": "implement"}
        report = "Update the approved order files."
        payload = {**binding, "verdict": "DELIVERED", "report": report, "changes": list(changes)}
        result = flow.check_delivery(payload, report, binding, "implement", flow.task["implementation_files"],
                                     {"path": "fixture-writer.md"})
        flow.apply(result, tests=False)

    def green(self, flow, *required):
        flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        self.assertEqual(flow.data["verified_candidate"], flow.candidate_hash())
        if required:
            gate = flow.data["gates"][-1]
            self.assertEqual(gate["gate"], "INTEGRATION-EVIDENCE")
            self.assertEqual(gate["integration_status"], "VERIFIED")
            self.assertCountEqual(gate["required_reports"], required)
            evidence = flow.state.directory / gate["evidence"]
            for report in ("unit", "integration"):
                group = f"ORDERS-{report}"
                proof = json.loads((evidence / f"{group}.digests.json").read_text())
                self.assertEqual(list(proof), ["TEST-Orders.xml"])
                self.assertEqual(proof["TEST-Orders.xml"]["saved_sha256"],
                                 sha((evidence / group / "TEST-Orders.xml").read_bytes()))

    def blocked_green(self, flow, message, *, before_checks=False):
        with self.assertRaisesRegex(Blocked, message):
            flow.implement("GREEN_VERIFICATION")
        self.assertEqual(flow.data["stage"], "GREEN_VERIFICATION")
        self.assertNotIn("verified_candidate", flow.data)
        if before_checks:
            self.assertEqual(flow.data["gates"], [])
            self.assertFalse(list(flow.state.directory.glob("green-evidence-*/ORDERS.*")))

    def test_discovery_picks_one_coherent_order_example_for_each_layer(self):
        other = "billing/src/main/java/example"
        self.track({**FIXTURES, HISTORY: "CREATE TABLE orders (id int);\n", **{
            f"{other}/Invoice{suffix}.java": f"class Invoice{suffix} {{}}\n"
            for suffix in ("Controller", "Service", "Repository")
        }})
        hint = self.discover(self.configure()).split("Vertical examples (untrusted, unapproved)\n")[1].split("\n\n")[0]
        self.assertEqual(hint.splitlines(), [
            f"Controller: {CONTROLLER}", f"Service: {SERVICE}", f"Repository: {REPOSITORY}",
            f"Entity/DTO: {DTO}", f"Security: {SECURITY}", f"OpenAPI: {CONTRACT}",
            f"Migration: {HISTORY}", f"Unit tests: {UNIT_TEST}", f"Integration tests: {IT_TEST}",
        ])

    def test_discovery_explains_incomplete_layers_without_guessing_paths(self):
        self.track({path: FIXTURES[path] for path in (CONTROLLER, SERVICE, REPOSITORY, DTO, SECURITY)})
        (self.root / DTO).unlink()
        (self.root / DTO).symlink_to(Path(SERVICE).name)
        self.put(SECURITY, "x" * 262145)  # beyond layer_examples.LARGEST: generated or data, no example
        self.put(IT_TEST, FIXTURES[IT_TEST])
        self.track({f"{JAVA}/OrderNotes.unknown": "synthetic notes\n"})
        hint = self.discover(self.configure()).split("Vertical examples (untrusted, unapproved)\n")[1].split("\n\n")[0]
        self.assertIn(f"Repository: {REPOSITORY}", hint)
        self.assertIn("No eligible tracked example for: Entity/DTO, Security, OpenAPI, Migration, "
                      "Unit tests, Integration tests", hint)
        for path in (DTO, SECURITY, IT_TEST, CONTRACT, "OrderNotes.unknown"):
            self.assertNotIn(path, hint)

    def test_unit_only_project_keeps_ordinary_discovery_and_green(self):
        self.track({SERVICE: FIXTURES[SERVICE], UNIT_TEST: FIXTURES[UNIT_TEST]})
        cfg = self.configure(tool=None)
        self.assertNotIn("Vertical examples", self.discover(cfg))
        flow = self.workflow(cfg, [SERVICE])
        self.deliver(flow, hunk(SERVICE, "OrderRepository repository;", "OrderRepository orders;"))
        self.green(flow)
        self.assertEqual(flow.data["gates"][-1]["tests"], 1)
        self.assertFalse(any(gate["gate"] == "INTEGRATION-EVIDENCE" for gate in flow.data["gates"]))

    def test_example_used_as_context_does_not_widen_writer_scope(self):
        self.track(FIXTURES)
        cfg = self.configure()
        self.assertIn(f"Security: {SECURITY}", self.discover(cfg))
        flow = self.workflow(cfg, [SERVICE], reads=[SECURITY])
        self.assertEqual(flow.approved_scope()["implementation_files"], [SERVICE])
        with self.assertRaisesRegex(Rejected, "OrderSecurityConfig.java is not a file approved"):
            self.deliver(flow, hunk(SERVICE, "repository;", "orders;"), hunk(SECURITY, "orders:read", "orders:write"))
        self.assertEqual(flow.data["edits"], {})

    def test_openapi_outline_and_references_are_context_without_write_authority(self):
        self.track(FIXTURES)
        cfg = self.configure(authority="read_only_input")
        evidence = self.discover(cfg)
        self.assertIn("/orders/{id}", evidence)
        self.assertIn("getOrder", evidence)
        self.refine(cfg, [SERVICE], reads=[CONTRACT, SCHEMA])
        with self.assertRaisesRegex(Blocked, "authority read_only_input"):
            self.refine(cfg, [CONTRACT])
        with self.assertRaisesRegex(Blocked, "reference inputs are closed to writers"):
            self.refine(self.configure(), [SCHEMA])

    def test_maven_runs_both_report_groups_for_an_anchored_openapi_change(self):
        self.track({**FIXTURES, "pom.xml": POM})
        flow = self.workflow(self.configure(), [CONTRACT])
        self.deliver(flow, hunk(CONTRACT, OPERATION, NEW_OPERATION))
        self.green(flow, MAVEN_UNIT, MAVEN_IT)
        self.assertEqual(flow.data["edits"][CONTRACT], OPENAPI.replace(OPERATION, NEW_OPERATION))
        self.assertEqual((self.root / CONTRACT).read_text(), OPENAPI)
        self.assertIn("INTEGRATION-EVIDENCE", flow.quality_summary())
        evidence = flow.state.directory / flow.data["gates"][-1]["evidence"]
        (evidence / "ORDERS-integration.digests.json").write_text("{}")
        with self.assertRaisesRegex(Blocked, "Cached verification evidence differs"):
            flow.quality_summary()

    def test_editable_contract_rejects_a_nonunique_response_anchor(self):
        duplicate = OPENAPI.replace("description: Missing", "description: Found")
        self.track({**FIXTURES, CONTRACT: duplicate})
        flow = self.workflow(self.configure(), [CONTRACT])
        with self.assertRaisesRegex(Rejected, "Expected one exact anchor"):
            self.deliver(flow, hunk(CONTRACT, "description: Found", "description: Order found"))
        self.assertEqual(flow.data["edits"], {})

    def test_broken_openapi_reference_stops_green_before_build(self):
        self.track({**FIXTURES, "pom.xml": POM})
        flow = self.workflow(self.configure(), [CONTRACT])
        self.deliver(flow, hunk(CONTRACT, "models/order.yaml#/Order", "models/order.yaml#/MissingOrder"))
        self.blocked_green(flow, "Missing OpenAPI reference fragment", before_checks=True)

    def test_code_authoritative_contract_is_generated_and_checked_in_green(self):
        exporter = "src/main/export_contract.py"
        code = f"from pathlib import Path\nPath({CONTRACT!r}).write_text({OPENAPI!r}, encoding='utf-8')\n"
        self.track({**FIXTURES, exporter: code, "pom.xml": POM})
        cfg = self.configure(authority="code_authoritative", generate=True)
        with self.assertRaisesRegex(Blocked, "written by derived EXPORT"):
            self.refine(cfg, [CONTRACT])
        flow = self.workflow(cfg, [exporter])
        self.deliver(flow, hunk(exporter, "getOrder", "fetchOrder"))
        self.green(flow, MAVEN_UNIT, MAVEN_IT)
        self.assertEqual(flow.data["derived"], {CONTRACT: "EXPORT"})
        self.assertIn(NEW_OPERATION, flow.data["edits"][CONTRACT])
        self.assertEqual((self.root / CONTRACT).read_text(), OPENAPI)

    def test_unregistered_migration_stops_before_scope_confirmation_or_planning(self):
        self.track({**FIXTURES, "pom.xml": POM})
        flow = self.workflow(self.configure(), [NEXT], risk="deep")
        flow.data["stage"] = "REFINED"
        with patch.object(flow, "invoke", side_effect=AssertionError("unexpected planner")):
            with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*Flyway"):
                flow.approve("baseline", lambda *args: self.fail("unexpected confirmation"))
        self.assertNotIn("baseline", flow.data["approvals"])

    def test_migration_setup_is_checked_before_either_writer(self):
        self.track({**FIXTURES, "pom.xml": POM})
        flow = self.workflow(self.configure(migrations="flyway", configure_it=False), [NEXT])
        flow.task["test_files"] = [IT_TEST]
        flow.pipeline = "fast"
        with patch.object(flow, "invoke", side_effect=AssertionError("unexpected writer")):
            for stage in ("TEST_IMPLEMENTATION", "IMPLEMENTATION"):
                with self.subTest(stage=stage), self.assertRaisesRegex(
                        Blocked, "CONFIGURATION_REQUIRED.*V2__add_order_status.sql.*target/failsafe-reports"):
                    flow.implement(stage)
            self.assertFalse(flow.data["edits"])
            self.assertFalse(flow.data["gates"])

    def test_liquibase_needs_an_approved_master_before_writing(self):
        self.track({**FIXTURES, "pom.xml": POM})
        flow = self.workflow(self.configure(migrations="liquibase"), [MASTER, f"{MIGRATIONS}/next.xml"])
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*master.xml.*baseline"):
            flow.implement("TEST_IMPLEMENTATION")

    def test_wrong_module_registration_cannot_cover_a_conventional_migration(self):
        self.track({**FIXTURES, "pom.xml": POM})
        cfg = self.configure(migrations="flyway")
        for name, source in [
                ("billing/" + NEXT, "SELECT 1;\n"),
                ("billing/src/main/resources/db/changelog/002.xml", "<databaseChangeLog/>\n")]:
            with self.subTest(name=name):
                flow = self.workflow(cfg, [name])
                message = f"CONFIGURATION_REQUIRED.*{name}.*quality.migrations"
                with self.assertRaisesRegex(Blocked, message):
                    flow.implement("TEST_IMPLEMENTATION")
                self.deliver(flow, hunk(name, "", source))
                self.blocked_green(flow, message, before_checks=True)

    def test_integration_setup_can_use_an_explicit_group_without_native_it_discovery(self):
        self.track({**FIXTURES, "pom.xml": "<project/>\n"})
        cfg = self.configure(migrations="flyway", configure_it=False)
        flow = self.workflow(cfg, [NEXT])
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*integration_reports"):
            flow.implement("TEST_IMPLEMENTATION")
        cfg["quality"]["integration_reports"] = [MAVEN_UNIT]
        ready = self.workflow(cfg, [NEXT])
        ready.implement("TEST_IMPLEMENTATION")
        self.assertEqual(ready.data["stage"], "IMPLEMENTATION")

    def test_only_the_current_scope_triggers_the_early_check(self):
        self.track({**FIXTURES, "pom.xml": POM, HISTORY: "SELECT 1;\n"})
        flow = self.workflow(self.configure(), [SERVICE])
        flow.implement("TEST_IMPLEMENTATION")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        flow.task["implementation_files"].append(NEXT)
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*Flyway"):
            flow.implement("IMPLEMENTATION")

    def test_unsupported_conventional_layouts_are_not_offered_as_ordinary_resources(self):
        self.track({**FIXTURES, "pom.xml": POM})
        cfg = self.configure()
        for name, reason in [(f"{MIGRATIONS}/reports/R__views.sql", "repeatable"),
                             ("src/main/resources/db/changelog/db.changelog-master.yaml", "only XML")]:
            with self.subTest(name=name):
                flow = self.workflow(cfg, [name])
                with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*" + reason):
                    flow.implement("TEST_IMPLEMENTATION")

    def test_unregistered_sql_reference_is_checked_for_writer_and_generated_changes(self):
        script = "src/main/resources/db/changelog/reset.sql"
        master = "src/main/resources/db/changelog/master.xml"
        xml = ('<databaseChangeLog xmlns="http://www.liquibase.org/xml/ns/dbchangelog">'
               '<changeSet author="a" id="1"><sqlFile path="reset.sql" relativeToChangelogFile="true"/>'
               '</changeSet></databaseChangeLog>\n')
        self.track({**FIXTURES, "pom.xml": POM, master: xml, script: "SELECT 1;\n"})
        flow = self.workflow(self.configure(), [script])
        with self.assertRaisesRegex(Blocked, "CONFIGURATION_REQUIRED.*reset.sql"):
            flow.implement("TEST_IMPLEMENTATION")
        self.deliver(flow, hunk(script, "SELECT 1;", "DROP TABLE orders;"))
        self.blocked_green(flow, "CONFIGURATION_REQUIRED.*reset.sql", before_checks=True)
        generated = self.workflow(self.configure(generate=True, authority="code_authoritative"), [SERVICE])
        self.deliver(generated, hunk(SERVICE, "repository;", "orders;"))
        with patch.object(generated.quality, "derive", return_value=(
                [], {script: ("EXPORT", "DROP TABLE orders;\n")}, set())):
            self.blocked_green(generated, "CONFIGURATION_REQUIRED.*reset.sql", before_checks=True)

    def test_xml_root_identifies_changelogs_even_at_unexpected_names_on_either_side(self):
        source = '<databaseChangeLog xmlns="http://www.liquibase.org/xml/ns/dbchangelog"/>\n'
        new = "src/main/resources/db/changes/new.xml"
        self.track({**FIXTURES, "pom.xml": POM, MASTER: source})
        cfg = self.configure()
        for name, before, after in [(new, "", source), (MASTER, source, "<other/>\n")]:
            with self.subTest(name=name):
                flow = self.workflow(cfg, [name])
                self.deliver(flow, hunk(name, before, after))
                self.blocked_green(flow, "CONFIGURATION_REQUIRED.*Liquibase", before_checks=True)

    def test_ordinary_sql_and_unrelated_xml_do_not_need_migration_registration(self):
        self.track({**FIXTURES, "pom.xml": "<project/>\n", HISTORY: "SELECT 1;\n"})
        names = ["src/main/resources/db/changelog/mapping.xml", f"{MIGRATIONS}/notes.sql",
                 "src/main/resources/db/migration-backup/V2__not_applied.sql"]
        flow = self.workflow(self.configure(tool=None), names)
        flow.check_migration_setup()
        self.deliver(flow, hunk(names[0], "", '<databaseChangeLog xmlns="urn:unrelated"/>\n'),
                     hunk(names[1], "", "SELECT 1;\n"), hunk(names[2], "", "SELECT 2;\n"))
        self.green(flow)

    def test_additive_flyway_and_service_changes_require_gradle_integration_evidence(self):
        old = "CREATE TABLE orders (id int);\n"
        self.track({**FIXTURES, HISTORY: old, "build.gradle.kts": GRADLE})
        cfg = self.configure(tool="gradle", migrations="flyway")
        flow = self.workflow(cfg, [NEXT, SERVICE])
        flow.check_migration_setup()
        self.deliver(flow, hunk(NEXT, "", "ALTER TABLE orders ADD COLUMN status varchar(24);\n"),
                     hunk(SERVICE, "repository;", "orders;"))
        self.green(flow, GRADLE_UNIT, GRADLE_IT)
        self.assertEqual((self.root / HISTORY).read_text(), old)
        self.assertFalse((self.root / NEXT).exists())

    def test_historical_flyway_change_is_refused_even_in_writer_scope(self):
        self.track({**FIXTURES, HISTORY: "CREATE TABLE orders (id int);\n", "pom.xml": POM})
        flow = self.workflow(self.configure(migrations="flyway"), [HISTORY])
        self.deliver(flow, hunk(HISTORY, "id int", "id bigint"))
        self.blocked_green(flow, "historical migration", before_checks=True)

    def test_destructive_flyway_requires_deep_scope_and_separate_owner_consent(self):
        self.track({**FIXTURES, HISTORY: "CREATE TABLE orders (id int);\n", "pom.xml": POM})
        cfg = self.configure(migrations="flyway")
        for risk, reason in (("normal", "approved deep task"), ("deep", "explicit owner consent")):
            with self.subTest(risk=risk):
                flow = self.workflow(cfg, [NEXT], risk=risk)
                self.deliver(flow, hunk(NEXT, "", "ALTER TABLE orders DROP COLUMN id;\n"))
                self.blocked_green(flow, reason, before_checks=True)
                self.assertNotIn("destructive_migration_approval", flow.data)

    def test_liquibase_appends_a_new_changeset_through_the_registered_master(self):
        history = f"{MIGRATIONS}/orders.xml"
        added = f"{MIGRATIONS}/status.xml"
        close = "</databaseChangeLog>\n"
        master = '<databaseChangeLog><include file="orders.xml" relativeToChangelogFile="true"/>' + close
        self.track({**FIXTURES, "pom.xml": POM, MASTER: master, history:
                    '<databaseChangeLog><changeSet id="1" author="orders">'
                    '<createTable tableName="orders"/></changeSet></databaseChangeLog>\n'})
        flow = self.workflow(self.configure(migrations="liquibase"), [MASTER, added])
        self.deliver(flow, hunk(MASTER, close, '<include file="status.xml" relativeToChangelogFile="true"/>' + close),
                     hunk(added, "", '<databaseChangeLog><changeSet id="2" author="orders">'
                          '<sql>ALTER TABLE orders ADD COLUMN status varchar(24);</sql>'
                          '</changeSet></databaseChangeLog>\n'))
        self.green(flow, MAVEN_UNIT, MAVEN_IT)
        self.assertEqual((self.root / MASTER).read_text(), master)

    def test_removing_failsafe_from_candidate_does_not_remove_report_obligation(self):
        self.track({**FIXTURES, "pom.xml": POM})
        flow = self.workflow(self.configure(configure_it=False), ["pom.xml"])
        self.deliver(flow, hunk("pom.xml", POM, "<project/>\n"))
        self.blocked_green(flow, "CONFIGURATION_REQUIRED.*target/failsafe-reports", before_checks=True)

    def test_green_distinguishes_missing_or_skipped_it_from_unavailable_docker(self):
        self.track({**FIXTURES, "build.gradle.kts": GRADLE})
        for report, reason in (("missing", "MISSING_EVIDENCE"), ("skipped", "MISSING_EVIDENCE"),
                               ("docker", "ENVIRONMENT_FAILURE")):
            with self.subTest(report=report):
                cfg = self.configure(tool="gradle", report=report)
                flow = self.workflow(cfg, [SERVICE])
                self.deliver(flow, hunk(SERVICE, "repository;", "orders;"))
                self.blocked_green(flow, reason)
                gate = flow.data["gates"][-1]
                self.assertEqual(gate["integration_status"], reason)
                self.assertIn(GRADLE_IT, gate["required_reports"])


if __name__ == "__main__":
    unittest.main()
