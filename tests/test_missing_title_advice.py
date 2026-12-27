"""A saved refinement without a title needs an explicit fresh answer."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main
from verrun.cli import cli
from verrun.intake import HEADINGS
from verrun.providers import AgentResult, ProcessResult
from verrun.task_views.stop_decisions import Stop, advised_step, continuation_decision

SOURCE = "shop-dsl/src/main/kotlin/P.kt"
TEST = "shop-dsl/src/test/kotlin/T.kt"


class Refiner:
    subscription = claude = True

    def __init__(self):
        self.cancel = Event()
        self.calls = 0

    def invoke(self, role, model, prompt, cwd, schema):
        self.calls += 1
        detail = dict(outcome="ready", risk="normal", pipeline="standard", verification="red",
                      paths=[SOURCE, TEST], test_files=[TEST], implementation_files=[SOURCE],
                      findings=["P.kt:1 existing behavior"], red_suite="pkg.T")
        if self.calls > 1:
            detail["title"] = "Handle empty input"
        report = "# F001\n\n" + "\n".join(f"## {h}\n\nHandle empty input.\n" for h in HEADINGS)
        item = dict(verdict="DELIVERED", changes=[], report=report, refinement=detail)
        return AgentResult(ProcessResult(["fake"], 0, 1.0, json.dumps(item), ""), item, model["model"], {}, "fake")


class MissingTitleDecision(unittest.TestCase):
    def test_only_the_specific_saved_refusal_suggests_a_call_and_still_needs_the_owner(self):
        message = "Invalid refinement title: a title is required"
        stop = Stop("BLOCKED", "REFINING", message, saved_missing_title=True)
        self.assertEqual(advised_step(stop), "fresh_answer")
        self.assertEqual(continuation_decision(stop, calls_remaining_in_allowance=1).category, "owner_required")
        for other in (Stop("BLOCKED", "REFINING", message),
                      Stop("BLOCKED", "IMPLEMENTATION", message, saved_missing_title=True),
                      Stop("BLOCKED", "REFINING", message + "!", saved_missing_title=True)):
            self.assertEqual(advised_step(other), "fix_and_resume")


class MissingTitleAdvice(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in (SOURCE, TEST):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("class Example\n")
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Fixture", "-c",
                      "user.email=fixture@example.invalid", "commit", "-qm", "Fixture"]):
            subprocess.run(["git", *args], cwd=self.root, check=True)
        fixture = Path(__file__).parent / "fixtures/maven-project/.verrun"
        shutil.copytree(fixture, self.root / ".verrun", ignore=shutil.ignore_patterns("local", "verrun.local.toml"))
        self.refiner = Refiner()
        self.enterContext(patch.object(main, "Providers", return_value=self.refiner))
        self.command("new", "bug", "Handle empty input")

    def command(self, *args, expected=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = main.main(list(args), self.root)
        self.assertEqual(code, expected, output.getvalue())
        return output.getvalue()

    def test_plain_resume_replays_but_the_advised_command_asks_once(self):
        stopped = self.command("refine", "F001", expected=1)
        self.assertIn("Invalid refinement title: a title is required", stopped)
        self.assertEqual(self.refiner.calls, 1)
        retry = f"{cli()} resume F001 --retry-agent"
        self.assertIn(retry, stopped)
        self.assertIn("Invalid refinement title: a title is required", self.command("resume", "F001", expected=1))
        self.assertEqual(self.refiner.calls, 1)
        status = json.loads(self.command("status", "F001", "--json"))["tasks"][0]
        self.assertEqual(status["next"]["commands"], [f"{cli()} setup", retry])
        self.assertEqual(status["operator_status"]["reason_code"], "replayed_answer")
        self.command("resume", "F001", "--retry-agent")
        self.assertEqual(self.refiner.calls, 2)
        self.assertEqual(json.loads(self.command("status", "F001", "--json"))["tasks"][0]["stage"], "REFINED")

    def test_without_the_saved_answer_the_next_resume_already_asks_again(self):
        self.command("refine", "F001", expected=1)
        saved, = (self.root / ".verrun/local/F001/deliverables").glob("*.json")
        saved.unlink()
        self.assertNotIn("--retry-agent", self.command("status", "F001", "--json"))
        self.command("resume", "F001")
        self.assertEqual(self.refiner.calls, 2)


if __name__ == "__main__":
    unittest.main()
