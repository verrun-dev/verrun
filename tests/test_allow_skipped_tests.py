"""Exercise optional legacy skips using local builds and synthetic report data only."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from isolated_git import isolated_git
from verrun import candidate_views, checkpoints, commit, main, readiness, verification_coverage
from verrun.core import Blocked, State, identity, load_config
from verrun.evidence.inventory import inventory
from verrun.evidence.junit import JUnitParser
from verrun.quality import Quality, marked_assertions, passed
from verrun.verification import skips
from verrun.workflow import Workflow, gate_line

ENABLE = {"strictness": {"allow_skipped_tests": True}}
MIXED = dict(tests=3, skipped=1, errors=0, failures=0)


def report(skipped):
    cases = "".join(f'<testcase name="test_add[{n}]">' + ("<skipped/>" if n == skipped else "")
                    + "</testcase>" for n in range(2))
    xml = f'<testsuite name="test" tests="2" failures="0" errors="0" skipped="1">{cases}</testsuite>'
    return inventory(JUnitParser().parse(xml.encode()).suites)


class SkippedEvidenceTest(unittest.TestCase):
    def test_only_an_explicit_choice_admits_a_partial_group(self):
        for cfg in ({}, {"strictness": {}}, {"strictness": {"profile": "flow"}}):
            self.assertFalse(skips.allowed(cfg))
        with self.assertRaises(Blocked):
            skips.allowed({"strictness": {"allow_skipped_tests": "yes"}})
        zero = SimpleNamespace(code=0)
        self.assertFalse(passed(zero, MIXED))
        self.assertTrue(passed(zero, MIXED, allow_skipped=True))
        self.assertFalse(passed(SimpleNamespace(code=1), MIXED, allow_skipped=True))
        for change in (dict(skipped=3), dict(skipped=-1), dict(skipped=True), dict(tests=0),
                       dict(failures=1), dict(errors=1)):
            with self.subTest(change=change):
                self.assertFalse(passed(zero, {**MIXED, **change}, allow_skipped=True))

    def test_required_integration_group_needs_fresh_evidence_and_its_own_executed_test(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pattern = "target/failsafe-reports/TEST-*.xml"
        coverage = verification_coverage.Coverage(required={"it": pattern})
        check = dict(name="BUILD", reports={"it": pattern})
        record = dict(MIXED, gate="BUILD", passed=True, skips_allowed=True, exit_code=0, reports={"it": MIXED})

        def status():
            return verification_coverage.task_evidence(coverage, [check], [record], folder)[0]
        self.assertEqual(status(), "MISSING_EVIDENCE")
        (folder / "BUILD-it.digests.json").write_text("{}")
        self.assertEqual(status(), "VERIFIED")
        record["reports"]["it"] = dict(MIXED, skipped=3)
        self.assertEqual(status(), "MISSING_EVIDENCE")

    def test_same_number_of_skips_cannot_hide_a_different_case_or_group(self):
        quality = Quality(ENABLE)
        quality.inventories = {"A": report(0)}
        self.assertEqual(quality.compare_baseline_inventory({"A": report(0)}), [])
        for known in ({"A": report(1)}, {"B": report(0)}, {}, {"A": dict(report(0))}):
            with self.assertRaisesRegex(Blocked, "newly skipped"):
                quality.compare_baseline_inventory(known)

    def test_required_red_and_preserve_remain_strict(self):
        quality = Quality(ENABLE)
        record = dict(MIXED, gate="BUILD", passed=True, skips_allowed=True, exit_code=0)
        self.assertFalse(marked_assertions(SimpleNamespace(code=1), dict(MIXED, failures=1), [{}], {}, {}))
        case = {"module": "", "suite": "Calc", "class": "Calc", "name": "regression"}
        quality.ran = {"BUILD": [(case, "skipped")]}
        records = [record]
        quality.red_in_green({"red_tests": [case]}, records)
        self.assertEqual((records[-1]["gate"], records[-1]["passed"]), ("RED-IN-GREEN", False))
        with self.assertRaisesRegex(Blocked, "Preserve"):
            Workflow.preserved_inventory([record])

    def test_replay_requires_policy_inventory_and_consistent_groups(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        folder = root / "green-evidence-run"
        folder.mkdir()
        (folder / "BUILD.log").write_text("OK")
        record = dict(MIXED, gate="BUILD", passed=True, skips_allowed=True, exit_code=0, reports={"a": MIXED},
                      candidate="candidate", evidence=folder.name, baseline_inventory={"evidence": "baseline-inventory"})
        checkpoint = dict(records=[record], policy_hash="p", baseline_commit="b",
                          evidence=checkpoints.evidence_manifest(root, folder))

        def replay(allow):
            return checkpoints.checked_records(root, checkpoint, "b", "p", stage="green", passing=True,
                                               complete=True, allow_skipped=allow)
        self.assertEqual(replay(True), [record])
        with self.assertRaises(Blocked):
            replay(False)
        groups = {"a": dict(MIXED, tests=1), "b": dict(MIXED, tests=2, skipped=0)}
        for change in (dict(baseline_inventory=None), dict(skips_allowed=False), dict(tests=4),
                       dict(reports=groups), dict(reports={}), dict(exit_code=1), dict(skipped=0)):
            checkpoint["records"] = [dict(record, **change)]
            with self.subTest(change=change), self.assertRaises(Blocked):
                replay(True)


class LocalProjectTest(unittest.TestCase):
    def test_workspace_check_green_replay_review_and_commit_use_executed_counts(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_git(parent / "home"))
        root = parent / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", root)
        settings = root / ".verrun/verrun.toml"
        tests = root / "tests/test_calc.py"
        tests.write_text(tests.read_text() + '\n    @unittest.skip("not available")\n    def test_old(self): pass\n')
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                                     "commit", "-qm", "Local fixture"]):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
        old = readiness.setup_digest(load_config(settings))
        with redirect_stdout(StringIO()):
            self.assertNotEqual(main.main(["check"], root), 0)
        settings.write_text(settings.read_text() + "\n[strictness]\nallow_skipped_tests = true\n")
        cfg = load_config(settings)
        self.assertNotEqual(readiness.setup_digest(cfg), old)
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main.main(["check"], root), 0, output.getvalue())
        self.assertIn("2 executed · 1 skipped (allowed)", output.getvalue())
        self.assertNotIn("a skipped test has not passed", output.getvalue())
        local = root / cfg["verrun"]["local_directory"]
        task = dict(id="F001", directory=".verrun/local/tasks/F001", kind="improvement",
                    implementation_files=["src/calc.py"], test_files=[], verification="green", production_changed=True)
        flow = Workflow(root, cfg, task, State(local / "F001", task), None, Quality(cfg))
        edits = {"src/calc.py": (root / "src/calc.py").read_text() + "\n# Edited\n"}
        flow.data.update(baseline=identity(root, cfg), edits=edits, policy_hash=flow.policy_hash())
        flow.state.save()
        with redirect_stdout(StringIO()):
            run = flow.quality_run("green")
            self.assertTrue(all(r["passed"] for r in run), run)
            self.assertEqual(flow.quality_run("green"), run)
        self.assertFalse(list((local / "cache/baseline").glob("*/metadata.json")))
        flow.data["verified_candidate"] = candidate = flow.candidate_hash()
        self.assertIn("2 executed · 1 skipped", gate_line(run[-1]))
        self.assertIn("2 executed · 1 skipped", flow.quality_summary())
        self.assertIn("2 executed · 1 skipped", candidate_views.gate_lines(run)[-1])
        evidence = commit.candidate_evidence(flow.data, candidate)
        self.assertEqual((evidence["tests"], evidence["skipped"]), (2, 1))
