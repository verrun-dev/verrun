"""Static targets and an owner's live version assertion are independent requirements."""
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import migrations
from verrun.core import Blocked, quality_checks, read_manifest
from verrun.quality import Quality

MASTER = "app/src/main/resources/db/changelog/master.xml"
LEAF = MASTER.replace("master", "next")
START = '<databaseChangeLog xmlns="http://www.liquibase.org/xml/ns/dbchangelog">'
END = "</databaseChangeLog>"
PATTERN = "app/target/failsafe-reports/TEST-*.xml"
LINE = "VERRUN_POSTGRESQL_SERVER_VERSION_NUM=140012"


class DatabaseTarget(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / MASTER).parent.mkdir(parents=True)
        (self.root / MASTER).write_text(START + END)
        (self.root / "pom.xml").write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modules><module>app</module></modules>'
            '<properties><postgresql.target.version>14.12</postgresql.target.version></properties></project>')
        self.manifest = read_manifest(self.root, ["pom.xml", MASTER])[1]

    def inspect(self, condition, sql="SELECT 1"):
        options = dict(migrations=[dict(tool="liquibase", locations=[str(Path(MASTER).parent)], master=MASTER)])
        edits = {MASTER: START + '<include file="next.xml" relativeToChangelogFile="true"/>' + END,
                 LEAF: START + '<changeSet id="1" author="owner"><preConditions>' + condition +
                 '</preConditions><sql>' + sql + '</sql></changeSet>' + END}
        return migrations.inspect(self.root, options, self.manifest, edits)

    def test_wrong_dbms_stops_even_when_the_sql_itself_would_run(self):
        with self.assertRaisesRegex(Blocked, "PostgreSQL 14.12"):
            self.inspect('<dbms type="h2"/>')

    def test_negative_and_alternative_dbms_conditions_are_not_direct_requirements(self):
        self.inspect('<not><dbms type="h2"/></not>')
        self.inspect('<or><dbms type="h2"/><dbms type="postgresql"/></or>')

    def test_metadata_from_another_reactor_does_not_apply(self):
        path = self.root / "pom.xml"
        path.write_text(path.read_text().replace(">app<", ">other<"))
        self.manifest = read_manifest(self.root, ["pom.xml", MASTER])[1]
        self.inspect('<dbms type="h2"/>')

    def test_changed_metadata_cannot_remove_the_target(self):
        (self.root / "pom.xml").write_text("<project/>")
        with self.assertRaisesRegex(Blocked, "source changed"):
            self.inspect('<dbms type="h2"/>')

    def test_known_unsupported_operation_ignores_comments_and_quoted_text(self):
        self.inspect('<dbms type="postgresql"/>', "SELECT 'MERGE INTO'; -- MERGE INTO x")
        with self.assertRaisesRegex(Blocked, "MERGE"):
            self.inspect('<dbms type="postgresql"/>', "merge /* note */ into x using y on true")


class VersionCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.check = dict(name="DATABASE", argv=["dbcheck"], reports={"it": PATTERN}, postgresql_version="14.12")
        self.options = dict(checks=[self.check], build_directories=["target"], integration_reports=[PATTERN],
                            diff=["git", "diff", "--check"], red=dict(argv=["tests"], reports="target/red.xml"))

    def test_version_bound_to_integration_group(self):
        quality_checks(self.options)
        self.options["integration_reports"] = []
        with self.assertRaisesRegex(Blocked, "integration"):
            quality_checks(self.options)

    def test_rejects_ambiguous_version_and_optional_checks(self):
        for change in [dict(postgresql_version=v) for v in ("14", "14.001", "14.12.0", 14.12, None)] + [
                dict(when="production"), dict(java=21, needs="JDK")]:
            with self.subTest(change=change), self.assertRaises(Blocked):
                quality_checks(dict(self.options, checks=[dict(self.check, **change)]))

    def check_output(self, text, code=0):
        quality = Quality({"quality": self.options}, cache=self.root / "cache")
        def build(*args):
            xml = self.root / PATTERN.replace("*", "Db")
            xml.parent.mkdir(parents=True, exist_ok=True)
            xml.write_text('<testsuite name="Db" tests="1" errors="0" failures="0">'
                           '<testcase classname="Db" name="migration"/></testsuite>')
            return SimpleNamespace(code=code, stdout=text, stderr=""), dict(gate="DATABASE", exit_code=code)
        quality.process = Mock(side_effect=build)
        return quality.check(self.check, self.root, self.root / "evidence", None)

    def test_one_exact_version_and_real_report_are_needed(self):
        record = self.check_output("start\n" + LINE + "\n")
        self.assertTrue(record["passed"])
        self.assertEqual(record["postgresql_version"], "14.12")
        self.assertEqual(record["tests"], 1)

    def test_clean_xml_alone_or_contradictory_versions_cannot_pass(self):
        wrong = LINE.replace("140012", "140013")
        for text in ["", "H2", wrong, LINE+"0", "echo "+LINE, LINE+"\n"+wrong, LINE+"\n"+LINE]:
            with self.subTest(text=text):
                self.assertFalse(self.check_output(text)["passed"])

    def test_correct_version_cannot_replace_a_failed_build(self):
        self.assertFalse(self.check_output(LINE, code=1)["passed"])
