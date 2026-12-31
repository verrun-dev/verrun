"""A release bump between two Git deliveries must neither replay the first nor excuse a failed check."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_feature_delivery as fixture
import test_managed_feature as managed
from verrun import __version__, main as app, providers, rules
from verrun.cli_commands.batch_run import BatchRunner
from verrun.core import Blocked
from verrun.features import private, runner


class UpgradeDelivery(managed.Fixture):
    def test_resume_reproves_the_integrated_part_and_runs_the_owner_check(self):
        acceptance = self.root / fixture.ACCEPTANCE
        acceptance.parent.mkdir()
        acceptance.write_text(fixture.OWNER_CHECK)
        start = managed.commit(self.root)
        managed.git(self.root, "config", "user.name", "Test")
        managed.git(self.root, "config", "user.email", "owner@example.invalid")
        self.enterContext(patch.object(app, "IsolatedExecution", fixture.FakeSandbox))
        self.enterContext(patch.object(app, "unattended_execution_available", return_value=True))
        self.enterContext(patch.object(providers, "executable_for", side_effect=AssertionError("real provider")))
        self.enterContext(patch.object(providers.Providers, "ready", return_value="synthetic provider"))
        prompts, calls = [], []
        out = self.enterContext(redirect_stdout(StringIO()))

        def invoke(role, model, prompt, cwd, schema):
            _, key, _, stage, _ = prompt.split(maxsplit=4)
            calls.append((key, stage))
            payload = {"task_id": key, "stage": stage, "verdict": "DELIVERED", "changes": [],
                       "report": "Synthetic report.", **fixture.response(key, stage)}
            if "previous_findings" in json.loads(schema.read_text())["required"]:
                payload["previous_findings"] = []
            process = providers.ProcessResult(["fake"], 0, 0.01, "", "")
            return providers.AgentResult(process, payload, model["model"], {}, "fake-session")

        self.enterContext(patch.object(providers.Providers, "invoke", side_effect=invoke))
        doc = {"version": 1, "requirements": ["R1", "R2"], "parts": [fixture.part(1), fixture.part(2)]}

        def launch(resume=False):
            args = SimpleNamespace(resume=True) if resume else SimpleNamespace(
                feature_id=self.key, kind="feature", acceptance=fixture.ACCEPTANCE)
            return runner.run(self.root, self.cfg, args, "feature", None if resume else doc,
                              command=app.main, ask=lambda text: prompts.append(text) or "yes")

        original = BatchRunner._isolated_part

        def pause(batch, root, cfg, key, *args):
            if key == "F002":
                return 23
            return original(batch, root, cfg, key, *args)

        with patch.object(BatchRunner, "_isolated_part", pause):
            self.assertEqual(launch(), 23, out.getvalue())
        clone = private.location(self.root, self.key)
        first = managed.git(clone, "rev-parse", "HEAD")
        self.assertNotEqual(first, start)
        progress = clone / ".verrun/local/batch/progress.json"
        original_bytes = progress.read_bytes()
        state = json.loads(original_bytes)
        self.assertEqual(state["applied"], [first])
        initial_calls = list(calls)
        self.assertEqual({key for key, _ in calls}, {"F001"})

        engine = self.home / "engine"
        shutil.copytree(rules.CONTROLLER, engine, ignore=shutil.ignore_patterns("__pycache__"))
        self.enterContext(patch.object(rules, "CONTROLLER", engine))
        header = engine / "__init__.py"
        header.write_text(header.read_text().replace(__version__, "98.2.1b4"))
        self.enterContext(patch.object(private, "__version__", "98.2.1b4"))
        self.enterContext(patch("verrun.features.resume.__version__", "98.2.1b4"))
        guard = engine / "quality.py"
        saved = guard.read_bytes()
        guard.write_bytes(saved + b"\n# Different checks\n")
        for pending in (False, True):
            if pending:
                progress.write_text(json.dumps(dict(state, pending=first, applied=[])))
            before = progress.read_bytes()
            with self.assertRaisesRegex(Blocked, "F001.*different rules") as stopped:
                launch(True)
            self.assertIn("settings that checked F001", str(stopped.exception))
            self.assertIn("feature --resume " + self.key, str(stopped.exception))
            self.assertEqual(progress.read_bytes(), before)
            self.assertEqual(len(prompts), 1)
            self.assertEqual(calls, initial_calls)
            self.assertEqual(managed.git(clone, "rev-parse", "HEAD"), first)
        # Recover the pending Git fast-forward under unchanged rules. The second part
        # passes its own tests but violates the independent acceptance requirement.
        guard.write_bytes(saved)
        self.assertEqual(launch(True), 1, out.getvalue())
        self.assertIn("pending commit for F001", prompts[-1])
        self.assertIn("98.2.1b4", prompts[-1])
        self.assertEqual([call for call in calls if call[0] == "F001"], initial_calls)
        self.assertIn(("F002", "final-review"), calls)
        self.assertEqual(managed.git(clone, "rev-parse", "HEAD^"), first)
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), start)
        self.assertEqual(managed.git(self.root, "branch", "--list", "verrun/" + self.key), "")
        self.assertIn("verrun check passed on exactly this tree", out.getvalue())
        self.assertRegex(out.getvalue(), r"Accepted\s+NO\s+exit code 2")


if __name__ == "__main__":
    unittest.main()
