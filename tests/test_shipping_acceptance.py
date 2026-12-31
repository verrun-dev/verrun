"""A private feature has to pass an independent receipt check before the branch returns."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_feature_delivery as fixture
import test_managed_feature as managed
from verrun import main as app, providers

ORIGINAL = """def checkout(total, receipt):
    fee = 0 if total >= 500 else 49
    receipt.write_text(str(fee))
    return fee
"""
CORRECT = ORIGINAL.replace(">= 500", ">= 600")
WRITER_TEST = """from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from shipping import checkout

class ShippingTest(unittest.TestCase):
    def test_below_and_above(self):
        with TemporaryDirectory() as directory:
            receipt = Path(directory) / "receipt"
            self.assertEqual(checkout(599, receipt), 49)
            self.assertEqual(checkout(601, receipt), 0)
"""
OWNER_CHECK = """from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / "src"))
from shipping import checkout

receipt = Path("receipt")
for total, expected in ((599, 49), (600, 0), (601, 0)):
    if checkout(total, receipt) != expected:
        raise SystemExit(21)
    if int(receipt.read_text()) != expected:
        raise SystemExit(22)
"""


class ShippingAcceptanceTest(managed.Fixture):
    def exercise(self, proposal, rejection=None):
        (self.root / "src/shipping.py").write_text(ORIGINAL)
        (self.root / "acceptance.py").write_text(OWNER_CHECK)
        start = managed.commit(self.root)
        managed.git(self.root, "config", "user.name", "Test")
        managed.git(self.root, "config", "user.email", "test@example.invalid")
        part = dict(fixture.part(1), title="Raise free shipping threshold to 600 and save the fee",
                    carries=["src/shipping.py"], implementation_files=["src/shipping.py"],
                    test_files=["tests/test_shipping.py"])
        plan = self.home / "shipping.json"
        plan.write_text(json.dumps({"version": 1, "requirements": ["R1"], "parts": [part]}))

        def invoke(role, model, prompt, cwd, schema):
            self.assertFalse((Path(cwd) / "acceptance.py").exists())
            self.assertNotIn("SystemExit(21)", prompt)
            _, key, _, stage, _ = prompt.split(maxsplit=4)
            result = fixture.response(key, stage)
            if stage == "refine":
                result["refinement"].update({k: part[k] for k in ("title", "implementation_files", "test_files")})
                result["refinement"].update(paths=["src/shipping.py"], findings=["Free shipping starts at 500."])
                result["report"] = result["report"].replace(fixture.part(1)["title"], part["title"])
            elif stage == "tests":
                result["changes"] = [dict(path=part["test_files"][0], before="", after=WRITER_TEST)]
            elif stage == "implement":
                result["changes"] = [dict(path=part["implementation_files"][0], before=ORIGINAL, after=proposal)]
            data = dict(task_id=key, stage=stage, verdict="DELIVERED", changes=[], report="Synthetic report.")
            data.update(result)
            if "previous_findings" in json.loads(schema.read_text())["required"]:
                data["previous_findings"] = []
            return providers.AgentResult(providers.ProcessResult(["fake"], 0, 0.01, "", ""), data,
                                         model["model"], {}, "fake-session")

        with (
            patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False),
            patch.object(app, "terminal_answer", return_value="yes"),
            patch.object(app, "IsolatedExecution", fixture.FakeSandbox),
            patch.object(app, "unattended_execution_available", return_value=True),
            patch.object(providers, "executable_for", side_effect=AssertionError("real provider")),
            patch.object(providers.Providers, "ready", return_value="synthetic provider"),
            patch.object(providers.Providers, "invoke", side_effect=invoke),
            redirect_stdout(StringIO()) as out,
        ):
            code = app.main(["feature", str(plan), "--auto", "--name", "Shipping", "--acceptance", "acceptance.py"],
                            self.root)
        self.assertEqual(code, 1 if rejection else 0, out.getvalue())
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), start)
        branch = "verrun/shipping"
        report = json.loads(subprocess.check_output(
            [sys.executable, "-B", "-m", "verrun", "report", branch, "--json"], cwd=self.root,
            env={**os.environ, "PYTHONPATH": str(SRC)}))
        saved, = report["parts"]
        self.assertEqual((report["integrated"], saved["verification"], saved["tests"]), (1, "GREEN", 3))
        if rejection:
            self.assertIn(f"exit code {rejection}", out.getvalue())
            self.assertEqual(report["stage"], "PAUSED")
            self.assertFalse(managed.git(self.root, "branch", "--list", branch))
        else:
            self.assertIn("acceptance.py passed in a fresh clone", out.getvalue())
            self.assertEqual((report["stage"], report["acceptance"]), ("COMPLETED", True))
            self.assertEqual(report["tip"], managed.git(self.root, "rev-parse", branch))
            self.assertEqual(report["tip"], saved["commit"])
            self.assertEqual(managed.git(self.root, "rev-parse", branch + "^"), start)

    def test_exclusive_boundary_fails_the_owner_check(self):
        self.exercise(CORRECT.replace(">= 600", "> 600"), rejection=21)

    def test_stale_saved_fee_fails_the_owner_check(self):
        stale = CORRECT.replace("receipt.write_text", "if not receipt.exists():\n        receipt.write_text")
        self.exercise(stale, rejection=22)

    def test_correct_receipt_returns_a_branch_with_a_reloadable_report(self):
        self.exercise(CORRECT)
