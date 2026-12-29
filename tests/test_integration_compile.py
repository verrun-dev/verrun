"""A compiler failure can explain absent integration reports but cannot replace them."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.quality import Quality
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.providers import ProcessResult
from verrun.workflow import Workflow
from verrun.verification_coverage import Coverage


SOURCE = "orders/src/main/kotlin/shop/ReturnController.kt"
JAVA = "orders/src/main/java/shop/Returns.java"
GOAL = ("[ERROR] Failed to execute goal org.jetbrains.kotlin:kotlin-maven-plugin:2.3.21:compile "
        "(compile) on project orders: Compilation failure: Compilation failure:")
LOCATION = "[ERROR] file://{root}/" + SOURCE + ":13:45 Unresolved reference 'ReturnService'."
OUTPUT = "[INFO] Building orders\n" + LOCATION + "\n" + GOAL + "\n[ERROR] -> [Help 1]"
REPORT = ('<testsuite name="shop" tests="1" failures="0" errors="0">'
          '<testcase classname="shop.{suite}" name="register"/></testsuite>')


class IntegrationCompileTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        reports = {"unit": "build/unit.xml", "it": "build/integration.xml"}
        cfg["quality"]["checks"] = [{"argv": ["mvn", "verify"], "name": "MAVEN", "reports": reports}]
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "verification": "green",
                "implementation_files": [SOURCE, JAVA], "test_files": [], "production_changed": True}
        local = root / cfg["verrun"]["local_directory"]
        self.flow = Workflow(root, cfg, task, State(local / "F001", task), None, Quality(cfg))
        for name in (SOURCE, JAVA):
            (root / name).parent.mkdir(parents=True)
            (root / name).write_text("original")
        fingerprint, manifest = read_manifest(root, [SOURCE, JAVA])
        base = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.flow.data.update(baseline=base, policy_hash=self.flow.policy_hash(), edits={SOURCE: "changed"})
        self.flow.state.save()
        self.enterContext(patch("verrun.workflow.identity", return_value=base))
        self.enterContext(patch.object(Quality, "runtime_identity", return_value=[{"mvn": ["fake", 1]}, {}]))
        scope = Coverage(required={"it": reports["it"]})
        self.enterContext(patch.object(self.flow, "integration_coverage", return_value=scope))
        self.enterContext(patch.object(Quality, "process", side_effect=self.build))
        self.output, self.stderr, self.code = OUTPUT, "", 1
        self.calls, self.groups, self.broken = [], (), False
        self.enterContext(redirect_stdout(StringIO()))

    def build(self, argv, cwd, evidence, name, *args, **kwargs):
        if argv[0] == "git":
            return ProcessResult(argv, 0, 0, "", ""), dict(gate=name, exit_code=0)
        self.assertEqual(argv, ["mvn", "verify"])
        self.calls.append(cwd.name)
        candidate = cwd.name == "candidate"
        code = self.code if candidate else int(self.broken)
        groups = self.groups if candidate else ("unit", "integration")
        for group in groups:
            (cwd / "build").mkdir(exist_ok=True)
            (cwd / "build" / (group + ".xml")).write_text(REPORT.format(suite=group))
        result = ProcessResult(argv, code, 0, self.output.format(root=cwd) if code else "", self.stderr)
        return result, dict(gate=name, exit_code=code)

    def test_cold_and_warm_compile_failure_require_a_new_passing_candidate(self):
        for content in ("changed", "second"):
            self.flow.data["edits"][SOURCE] = content
            records = self.flow.quality_run("green")
            self.assertFalse(records[-1]["passed"])
            self.assertEqual(records[-1]["integration_status"], "COMPILATION_FAILURE")
            self.assertIn("ReturnService", str(records[-2]["build_said"]))
            self.assertFalse(self.flow.data.get("quality_checkpoints"))
        self.assertCountEqual(self.calls, ["candidate", "inventory-baseline", "candidate"])
        self.code, self.groups = 0, ("unit",)
        self.assertEqual(self.flow.quality_run("green")[-1]["integration_status"], "MISSING_EVIDENCE")
        self.code, self.groups = 0, ("unit", "integration")
        self.assertEqual(self.flow.quality_run("green")[-1]["integration_status"], "VERIFIED")

    def test_java_compile_goal(self):
        self.flow.data["edits"] = {JAVA: "updated"}
        goal = GOAL.replace("org.jetbrains.kotlin:kotlin-maven-plugin", "org.apache.maven.plugins:maven-compiler-plugin")
        self.output = "[ERROR] {root}/" + JAVA + ":[12,3] ';' expected\n" + goal
        self.assertEqual(self.flow.quality_run("green")[-1]["integration_status"], "COMPILATION_FAILURE")

    def test_broken_source_is_not_a_correction_target(self):
        self.broken = True
        with self.assertRaisesRegex(Blocked, "baseline checks did not pass"):
            self.flow.quality_run("green")

    def test_unrelated_source_or_partial_report_never_earns_a_correction(self):
        for content, groups in [("original", ()), ("changed", ("unit",))]:
            self.groups = groups
            self.flow.data["edits"] = {SOURCE: content, JAVA: "changed"}
            self.assertEqual(self.flow.quality_run("green")[-1]["integration_status"], "MISSING_EVIDENCE")

    def test_unknown_output_and_a_different_exit_code_cannot_be_repaired(self):
        for self.code, self.stderr in ((124, ""), (1, "worker lost"), (0, "")):
            with self.subTest(code=self.code, stderr=self.stderr):
                self.assertEqual(self.flow.quality_run("green")[-1]["integration_status"], "MISSING_EVIDENCE")

    def test_no_guess_from_an_exit_code_clipped_summary_or_mixed_goals(self):
        other = GOAL.replace(":compile ", ":test-compile ")
        for output in ("", LOCATION, GOAL, OUTPUT.replace("{root}", "/tmp/other/candidate"),
                       OUTPUT + "\n" + other, OUTPUT + "\n" + GOAL, OUTPUT.replace(GOAL, other),
                       OUTPUT + "\n[ERROR] " + "x" * 900,
                       OUTPUT + "\n" + LOCATION.replace("ReturnController", "Unapproved")):
            with self.subTest(output=output):
                self.output = output
                self.assertEqual(self.flow.quality_run("green")[-1]["integration_status"], "MISSING_EVIDENCE")
