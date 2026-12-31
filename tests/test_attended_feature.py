"""Private plans without offline inputs still require explicit, scoped terminal build permits."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_composed_preserve as composition
import test_feature_delivery as fixture
import test_managed_feature as managed
from verrun import main as app, providers
from verrun.features import funnel, private
from verrun.kernel import Blocked
from verrun.verification import isolated_java


class AttendedFeatureTest(managed.Fixture):
    def setUp(self):
        super().setUp()
        managed.git(self.root, "config", "user.name", "Test")
        managed.git(self.root, "config", "user.email", "owner@example.invalid")
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.prompts, self.calls = [], []
        self.plan = self.home / "plan.json"
        self.plan.write_text(json.dumps({"version": 1, "requirements": ["R1", "R2"],
                                         "parts": [fixture.part(1), fixture.part(2)]}))
        self.start_args = ["feature", str(self.plan), "--auto", "--name", "Pilot"]
        self.enterContext(patch.object(providers, "executable_for", side_effect=AssertionError("real provider")))
        self.enterContext(patch.object(providers.Providers, "ready", return_value="synthetic provider"))
        self.enterContext(patch.object(providers.Providers, "invoke", side_effect=self.invoke))
        self.terminal = self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.enterContext(patch.object(app, "terminal_answer", side_effect=self.ask))
        self.enterContext(patch.object(app, "unattended_execution_available", return_value=False))
        self.approve = False

    def ask(self, question):
        self.prompts.append(question)
        if not self.approve and "Allow build checks" in question:
            return "no"
        return "yes"

    def invoke(self, role, model, prompt, cwd, schema):
        _, key, _, stage, _ = prompt.split(maxsplit=4)
        self.calls.append((key, stage))
        data = {"task_id": key, "stage": stage, "verdict": "DELIVERED", "changes": [],
                "report": "Synthetic report.", **fixture.response(key, stage)}
        if "previous_findings" in json.loads(schema.read_text())["required"]:
            data["previous_findings"] = []
        process = providers.ProcessResult(["fake"], 0, 0.01, "", "")
        return providers.AgentResult(process, data, model["model"], {}, "fake-session")

    def assert_outer_recovery(self, message):
        key, = private.unfinished(self.root)
        text = self.out.getvalue()
        line, = (line for line in text.splitlines() if message in line)
        self.assertIn(f"feature --resume {key}", line)
        self.assertNotIn("resume F001", text)
        self.assertNotIn("--authorize-claude", text)
        self.assertNotIn("--subscription-only", text)
        self.assertFalse(self.calls)

    def test_declined_permit_then_two_independent_permits_and_one_branch(self):
        with patch.object(isolated_java, "needs_local_builds", return_value=True):
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED, self.out.getvalue())
            self.assertIn("outside the OS sandbox", self.prompts[0])
            self.assertIn("Allow build checks", self.prompts[-1])
            self.assertIn("GREEN, UNITTEST", self.prompts[-1])
            self.assert_outer_recovery("Build permission was not granted")
            key, = private.unfinished(self.root)
            self.approve = True
            self.prompts.clear()
            self.assertEqual(app.main(["feature", "--resume", key], self.root), 0, self.out.getvalue())
        self.assertIn("outside the OS sandbox", self.prompts[0])
        permits = [q for q in self.prompts if "Allow build checks" in q]
        self.assertEqual(len(permits), 2)
        self.assertIn("F001", permits[0])
        self.assertIn("F002", permits[1])
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), self.start)
        self.assertEqual(managed.git(self.root, "rev-list", "--count", "HEAD..verrun/pilot"), "2")
        self.assertIn("Automatically for verrun/pilot", self.out.getvalue())
        self.assertIn("report verrun/pilot", self.out.getvalue())

    def test_preserve_plan_and_build_question_agree_on_launch_and_resume(self):
        plan = {"requirements": [{"id": "R1", "text": "Keep behavior"}], "assumptions": [],
                "scaffold": None, "parts": [composition.part(1), composition.part(2)]}
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(funnel, "_call", return_value=plan) as compose:
            for args in (["refactor", composition.BRIEF, "--name", "Reader"], ["resume", "Reader"]):
                self.prompts.clear()
                self.assertEqual(app.main(args, self.root), app.STOPPED, self.out.getvalue())
                self.assertIn("PRESERVE for every part", self.prompts[-2])
                self.assertTrue(self.prompts[-2].startswith("Reader\n2 parts"))
                self.assertIn("verrun/reader", self.prompts[-2])
                self.assertIn("PRESERVE, UNITTEST", self.prompts[-1])
                self.assertNotIn("RED, UNITTEST", self.prompts[-1])
                self.assertFalse(self.calls)
            compose.assert_called_once()

    def test_part_checks_keep_the_plan_label_and_allow_for_specification_reuse(self):
        plan = {"requirements": [{"id": "R1", "text": "Keep behavior"}], "assumptions": [],
                "scaffold": None, "parts": [composition.part(1), composition.part(2)]}
        self.approve = True
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(funnel, "_call", return_value=plan), \
                patch.object(app, "both_streams_terminal", return_value=True), \
                patch.object(app.precheck, "gate", return_value=False) as gate:
            self.assertNotEqual(app.main(["refactor", composition.BRIEF, "--name", "Reader"], self.root), 0)
        text = self.out.getvalue()
        self.assertIn("Automatic run · F001 · Extract reader 1", text)
        self.assertIn("saved specification", text)
        self.assertNotIn("1 planned call before", text)
        self.assertNotIn("resume F001 --auto", text)
        self.assertIn("F001", gate.call_args.kwargs["announce"])
        self.assertNotIn("--no-check", gate.call_args.kwargs["announce"])
        self.assertFalse(self.calls)

    def test_lost_terminal_keeps_recovery_in_the_outer_checkout(self):
        def lose_terminal(question):
            self.assertIn("Start this plan", question)
            self.terminal.return_value = False
            return "yes"

        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=lose_terminal):
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED, self.out.getvalue())
        self.assert_outer_recovery("Unattended candidate checks")

    def test_startup_stop_points_to_the_outer_order(self):
        unknown = {"state": app.delivery.UNKNOWN, "reason": "unavailable", "blockers": {}}
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app.delivery, "readiness", return_value=unknown):
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED, self.out.getvalue())
        self.assert_outer_recovery("When the files are in order")

    def test_nonterminal_cannot_use_attended_path(self):
        self.terminal.return_value = False
        with patch.object(isolated_java, "needs_local_builds", return_value=True):
            with self.assertRaisesRegex(Blocked, "interactive terminal"):
                app.main(self.start_args, self.root)
        self.assertFalse(self.prompts or self.calls)

    def test_mode_change_during_confirmation_does_not_grant_either_kind_of_permission(self):
        with patch.object(isolated_java, "needs_local_builds", side_effect=[True, False]):
            with self.assertRaisesRegex(Blocked, "build mode changed"):
                app.main(self.start_args, self.root)
        self.assertFalse(self.calls)

    def test_existing_or_explicit_tools_never_choose_host_even_if_broken(self):
        options = {"java_versions": [21]}
        os.environ.pop(isolated_java.VARIABLE, None)
        self.assertFalse(isolated_java.needs_local_builds({}, self.root))
        self.assertTrue(isolated_java.needs_local_builds(options, self.root))
        with patch.dict(os.environ, {isolated_java.VARIABLE: ""}):
            self.assertFalse(isolated_java.needs_local_builds(options, self.root))
        profile = isolated_java.offline_profile.location(self.root)
        profile.parent.mkdir(parents=True, mode=0o700)
        profile.symlink_to(self.home / "missing")
        self.assertFalse(isolated_java.needs_local_builds(options, self.root))


if __name__ == "__main__":
    unittest.main()
