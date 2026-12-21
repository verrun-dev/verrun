"""The permission for one automatic task covers its precheck and each copy checked during verification."""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import precheck
from verrun.build_execution import BuildExecution, BuildPermit, OPERATIONS, setup_digest
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.providers import ProcessResult
from verrun.quality import Quality
from verrun.workflow import Workflow

SOURCE, TEST = "src/calc.py", "tests/test_calc.py"


class FixtureExecution(BuildExecution):
    """Leave synthetic JUnit reports in the copy. No project command is executed."""
    mode, isolated = "isolated", True

    def __init__(self, root):
        super().__init__(root / "scratch")
        self.runs, self.probes = [], []
        self.damage = None

    def runtime_identity(self, quality, cwd):
        self.probes.append(quality.permit)
        return [{"python3": [sys.executable, 1]}, {}]

    def run(self, argv, cwd, *, runner, label, cancel, **options):
        self.runs.append((cwd.name, label))
        if cancel is not None and cancel.is_set():
            raise AssertionError("A previous check left the build cancelled")
        if label.startswith("DIFF-"):
            return ProcessResult(argv, 0, 0.01, "", "")
        if cwd.name == self.damage:
            (cwd / SOURCE).write_text("unapproved = True\n")
        red = label == "TEST-RED"
        failure = '<failure type="AssertionError" message="[F001] wrong sum"/>' if red else ""
        report = cwd / "build" / ("red.xml" if red else "tests.xml")
        report.parent.mkdir(exist_ok=True)
        report.write_text(
            f'<testsuite name="test_calc" tests="2" errors="0" failures="{int(red)}">'
            '<testcase classname="Calc" name="test_existing"/>'
            f'<testcase classname="Calc" name="test_sum">{failure}</testcase></testsuite>')
        return ProcessResult(argv, int(red), 0.01, "", "")


class WorkflowPermitTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        for name in (SOURCE, TEST):
            (root / name).parent.mkdir()
            (root / name).write_text("original = True\n")
        cfg = load_config(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", include_local=False)
        self.local = root / cfg["verrun"]["local_directory"]
        self.execution = FixtureExecution(root)
        self.permit = BuildPermit(root, "F001", setup_digest(cfg), "one-command", execution_mode="isolated")
        self.quality = Quality(cfg, self.local / "cache/consumers", root=root, task_id="F001",
                               permit=self.permit, execution=self.execution, require_permit=True)
        self.quality.attended = False
        task = {"id": "F001", "directory": ".verrun/local/tasks/F001", "verification": "red",
                "implementation_files": [SOURCE], "test_files": [TEST], "production_changed": True,
                "red_suite": "test_calc", "red_marker": "[F001]"}
        self.flow = Workflow(root, cfg, task, State(self.local / task["id"], task), None, self.quality)
        self.flow.auto = True
        fingerprint, manifest = read_manifest(root, [SOURCE, TEST])
        base = dict(commit="a" * 40, fingerprint=fingerprint, manifest=manifest, untracked=[])
        self.flow.data.update(baseline=base, policy_hash=self.flow.policy_hash(), edits={TEST: "new_test = True\n"})
        self.flow.state.save()
        self.enterContext(patch("verrun.workflow.identity", return_value=base))
        self.enterContext(patch("verrun.check.source_identity", return_value=base))
        self.enterContext(patch("verrun.precheck.readiness.read", return_value=("missing", None)))
        self.enterContext(patch("verrun.quality.java_runtimes", return_value={}))
        self.enterContext(patch("verrun.quality.run_process", side_effect=AssertionError("lost executor")))

    def preflight(self):
        flow = self.flow
        return precheck.gate(flow.root, flow.cfg, self.local, self.quality.cache, flow.task, flow.task["id"],
                             lambda line: None, quality=self.quality)

    def red(self):
        record, = self.flow.quality_run("red")
        self.assertTrue(record["passed"], record)
        self.flow.data["red_tests"] = record["red_tests"]
        self.flow.data["edits"][SOURCE] = "fixed = True\n"

    def test_writer_errors_stop_before_generation_and_a_cold_baseline(self):
        self.red()
        self.execution.runs.clear()
        for derived in ([], [{"name": "GENERATE", "paths": ["generated.txt"]}]):
            self.flow.cfg["quality"]["derived"] = derived
            self.quality.permit = replace(self.permit, setup_digest=setup_digest(self.flow.cfg))
            with self.subTest(derived=bool(derived)), patch.object(self.quality, "derive") as generate, \
                    patch.object(self.flow, "make_snapshot", wraps=self.flow.make_snapshot) as snapshot, \
                    patch.object(self.execution, "run", return_value=ProcessResult([], 3, 0, "whitespace", "")) as run:
                generate.return_value = ([], {}, set())
                records = self.flow.quality_run("green")
                self.assertEqual([c.kwargs["label"] for c in run.call_args_list], ["DIFF-1", "DIFF-2"])
                generate.assert_not_called()
                self.assertNotIn("inventory-baseline", [c.args[0].name for c in snapshot.call_args_list])
                self.assertEqual(records[-1]["reason"], "DIFF-1 failed first")

    def test_generated_failure_has_its_own_diff_and_stops_before_inventory(self):
        self.red()
        self.flow.cfg["quality"]["derived"] = [{"name": "GENERATE", "paths": ["a.txt"]}]
        self.quality.permit = replace(self.permit, setup_digest=setup_digest(self.flow.cfg))
        calls = []

        def generate(*args):
            calls.append("GENERATE")
            return [{"gate": "GENERATE", "passed": True}], {"a.txt": ("GENERATE", "text   \n")}, set()

        def run(argv, cwd, *, label, **kwargs):
            calls.append(label)
            return ProcessResult(argv, 3 if label == "DIFF-3" else 1, 0, "", "")

        with patch.object(self.quality, "derive", generate), patch.object(self.execution, "run", run), \
                patch("verrun.workflow_verification.progress.say") as say:
            records = self.flow.quality_run("green")
        self.assertEqual(calls, ["DIFF-1", "DIFF-2", "GENERATE", "DIFF-3"])
        self.assertEqual([r["gate"] for r in records[:4]], ["GENERATE", "DIFF-1", "DIFF-2", "DIFF-3"])
        self.assertIn("whitespace · failed · a.txt", str(say.call_args_list))
        self.assertEqual(records[-1]["reason"], "DIFF-3 failed first")

    def test_baseline_can_be_cancelled_while_preparing(self):
        self.red()
        started = []
        def capture(quality, workspace, evidence, suffix=""):
            if workspace.name == "inventory-baseline":
                started.append(quality.cancel is not None)
        with patch.object(Quality, "prepare", capture):
            self.flow.quality_run("green")
        self.assertEqual(started, [True])
        self.assertEqual([name for _, name in self.execution.runs if name.startswith("DIFF-")], ["DIFF-1", "DIFF-2"])

    def test_preflight_uses_the_command_executor_without_sharing_collected_results(self):
        self.assertTrue(self.preflight())
        self.assertEqual(self.execution.runs, [("tree", "UNITTEST")])
        self.assertTrue(self.execution.probes)
        self.assertTrue(all(item is self.permit for item in self.execution.probes))
        self.assertEqual(self.quality.inventories, {})

    def test_invalid_permission_blocks_preflight_and_candidate_before_runtime_discovery(self):
        for permit, reason in ((None, "permission for this command"),
                               (replace(self.permit, task_id="F002"), "another task"),
                               (replace(self.permit, root=self.local), "another repository"),
                               (replace(self.permit, setup_digest="changed"), "build setup changed"),
                               (replace(self.permit, execution_mode="local"), "local execution"),
                               (replace(self.permit, allowed_operations={"check"}), "does not cover probe")):
            self.quality.permit = permit
            for run in (self.preflight, self.red):
                with self.subTest(reason=reason, run=run.__name__), self.assertRaisesRegex(Blocked, reason):
                    run()
        self.assertEqual(self.execution.probes, [])
        self.assertEqual(self.execution.runs, [])

    def test_matching_runner_and_permit_cannot_be_reused_for_another_project_or_task(self):
        for key, value, reason in (("root", self.local, "another repository"), ("task_id", "F002", "another task")):
            with patch.object(self.quality, key, value):
                self.quality.permit = replace(self.permit, **{key: value})
                for run in (self.preflight, self.red):
                    with self.subTest(key=key, run=run.__name__), self.assertRaisesRegex(Blocked, reason):
                        run()
        self.assertEqual(self.execution.probes, [])
        self.assertEqual(self.execution.runs, [])

    def test_local_green_and_summary_continue_if_terminal_is_lost_but_a_new_red_stops(self):
        self.execution.mode, self.execution.isolated = "local", False
        self.quality.permit = replace(self.permit, execution_mode="local")
        self.flow.build_terminal = Mock(side_effect=[True, True, False])
        self.red()
        self.flow.quality_run("green")
        self.flow.data["verified_candidate"] = self.flow.candidate_hash()
        self.assertIn("Negative RED after GREEN: 1", self.flow.quality_summary())
        self.assertEqual(self.flow.build_terminal.call_count, 2, "once at entry to RED and once at entry to GREEN")
        before = len(self.execution.probes), len(self.execution.runs)
        with self.assertRaisesRegex(Blocked, "OS isolation"):
            self.flow.quality_run("red")
        self.assertEqual((len(self.execution.probes), len(self.execution.runs)), before)

    def test_cold_inventory_and_negative_control_keep_permission_and_executor(self):
        self.red()
        with patch.object(self.quality, "subrun", wraps=self.quality.subrun) as subrun:
            record = self.flow.quality_run("green")[-1]
        self.assertEqual(subrun.call_count, 2)
        self.assertEqual(record["negative_red"]["accepted"], 1)
        self.assertCountEqual([item for item in self.execution.runs if not item[1].startswith("DIFF-")],
                              [("candidate", "TEST-RED"), ("candidate", "UNITTEST"),
                               ("inventory-baseline", "UNITTEST"), ("negative", "TEST-RED")])

    def test_cold_inventory_and_negative_control_still_check_the_source_copy(self):
        self.red()
        for directory, reason in (("inventory-baseline", "Baseline inventory"), ("negative", "Negative RED")):
            self.execution.damage = directory
            with self.subTest(directory=directory), self.assertRaisesRegex(Blocked, reason + ".*changed source"):
                self.flow.quality_run("green")

    def test_each_secondary_build_needs_its_own_operation_on_the_original_permit(self):
        self.red()
        for operation, folder in (("baseline", "inventory-baseline"), ("red", "negative")):
            self.quality.permit = replace(self.permit, allowed_operations=OPERATIONS - {operation})
            with self.subTest(operation=operation), self.assertRaisesRegex(Blocked, "does not cover " + operation):
                self.flow.quality_run("green")
            self.assertNotIn(folder, [directory for directory, _ in self.execution.runs])


if __name__ == "__main__":
    unittest.main()
