"""Exercise the repository-local SARIF commands using only synthetic scanner output."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import main as cli
from verrun.core import Blocked
from verrun.rules import candidate_digest


class FindingCommands(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / ".verrun").mkdir()
        shutil.copyfile(ROOT / "tests/fixtures/python-project/.verrun/verrun.toml",
                        self.root / ".verrun/verrun.toml")
        self.file = self.root / "sample.sarif"
        self.local = self.root / ".verrun/local"
        self.result = {"ruleId": "example/rule", "message": {"text": "private scanner text"},
                       "locations": [{"physicalLocation": {"artifactLocation": {"uri": "src/calc.py"},
                                                            "region": {"startLine": 4}}}]}
        self.scan = {"tool": {"driver": {"name": "Synthetic"}}, "results": [self.result]}
        self.data = {"version": "2.1.0", "runs": [self.scan]}

    def command(self, *args, ok=True):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), patch.object(cli, "flow_for", side_effect=AssertionError):
            if not ok:
                with self.assertRaises(Blocked):
                    cli.main(["findings", *args], self.root)
                return None
            status = cli.main(["findings", *args], self.root)
        self.assertEqual(status, 0, stdout.getvalue() + stderr.getvalue())
        return json.loads(stdout.getvalue())

    def load(self, *flags, ok=True):
        self.file.write_text(json.dumps(self.data))
        return self.command("import", str(self.file), *flags, ok=ok)

    def test_deduplicates_and_registers_one_normal_task_with_no_report_prose(self):
        self.scan["results"] *= 150
        self.assertEqual(self.load(), {"unique_observations": 1, "stored": 1})
        item, = self.command("list")
        key = item["id"]
        self.assertEqual(item["status"], "OPEN")
        self.assertEqual(self.command("show", key), item)
        self.assertIn("src/calc.py", self.command("plan", key)["proposed_task"])
        self.assertFalse((self.local / "tasks").exists())
        task = self.command("fix", key)["task"]
        self.assertEqual(self.command("fix", key)["task"], task)
        self.assertEqual(len(list((self.local / "tasks").iterdir())), 1)
        for name in (self.local / "findings/index.json", self.local / "tasks" / task / "SPEC.md"):
            self.assertNotIn("private scanner text", name.read_text())

    def test_invalid_reports_refuse_atomically(self):
        self.load()
        before = (self.local / "findings/index.json").read_bytes()
        bad = deepcopy(self.result)
        self.scan["results"] = [self.result, bad]
        for uri in ("../outside", "src/../secret", "https://example.invalid/src", ".git/config", "src/%2E%2E/a"):
            bad["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] = uri
            with self.subTest(uri=uri):
                self.load(ok=False)
        self.file.write_text('{"version":"2.1.0","runs":[],"runs":[]}')
        self.command("import", str(self.file), ok=False)
        self.assertEqual((self.local / "findings/index.json").read_bytes(), before)

    def test_rescan_needs_separate_evidence_for_the_same_verified_patch(self):
        self.load()
        key = self.command("list")[0]["id"]
        task = self.command("fix", key)["task"]
        state = {"stage": "COMPLETED", "baseline": {"commit": "a"*40, "fingerprint": "b"*64},
                 "edits": {"src/calc.py": "fixed"}, "engine_commit": {"sha": "c"*40}}
        directory = self.local / task
        directory.mkdir()
        file = directory / "state.json"
        file.write_text(json.dumps(state))
        self.assertEqual(self.command("show", key)["status"], "TASK_REGISTERED")
        digest = candidate_digest(state)
        binding = {"baseline_commit": "a"*40, "source_fingerprint": "b"*64, "diff_hash": digest}
        state.update(verified_candidate=digest, gates=[{"evidence": "green-evidence-1", "passed": True,
                         "candidate": digest, "tests": 4}], final_review={"verdict": "APPROVED", "binding": binding},
                     approvals={"final": {"binding": {**binding, "tested": digest}}})
        file.write_text(json.dumps(state))
        self.assertEqual(self.command("show", key)["status"], "PATCH_VERIFIED")
        self.result["baselineState"] = "absent"
        self.load()
        self.scan.update(versionControlProvenance=[{"revisionId": "d"*40}], invocations=[{"executionSuccessful": True}])
        self.load("--confirm-rescan")
        self.assertEqual(self.command("show", key)["status"], "PATCH_VERIFIED")
        self.scan["versionControlProvenance"][0]["revisionId"] = "c"*40
        self.scan["invocations"][0]["executionSuccessful"] = False
        self.load("--confirm-rescan", ok=False)
        self.scan["invocations"][0]["executionSuccessful"] = True
        self.load("--confirm-rescan")
        self.assertEqual(self.command("show", key)["status"], "RESCAN_CONFIRMED")
        self.result["baselineState"] = "new"
        self.load()
        self.assertEqual(self.command("show", key)["status"], "OPEN")


if __name__ == "__main__":
    unittest.main()
