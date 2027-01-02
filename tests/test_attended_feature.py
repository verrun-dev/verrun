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
from verrun import main as app, providers, together
from verrun.features import funnel, private, receipts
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

    def test_small_first_part_budget_keeps_recovery_in_the_original_checkout(self):
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", return_value="y 2"):
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED, self.out.getvalue())
        output = self.out.getvalue()
        self.assertNotIn("approve F001", output)
        self.assertIn("feature --resume", output)
        self.assertLessEqual(len(self.calls), 2)
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), self.start)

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

    def test_first_permission_is_combined_and_second_waits_for_integrated_code(self):
        permits = {}
        original = app.Auto.allow_builds

        def confirm(question):
            if "Start this plan" in question:
                self.assertFalse(self.calls)
                self.assertIn("F001 only", question)
                self.assertIn("before F002", question)
                self.assertNotIn("build all", question)
            else:
                self.assertIn("F002 · Build checks", question)
                self.assertEqual(self.current_receipt()["integrated"], 1)
                self.assertEqual(set(permits), {"F001"})
                self.assertEqual({key for key, _ in self.calls}, {"F001"})
            return "y"

        def observe(auto, flow):
            allowed = original(auto, flow)
            if allowed:
                permits[flow.task["id"]] = auto.permit
            return allowed

        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app.Auto, "allow_builds", observe), \
                patch.object(app, "terminal_answer", side_effect=confirm) as answer:
            self.assertEqual(app.main(self.start_args, self.root), 0, self.out.getvalue())
        self.assertEqual(answer.call_count, 2)
        self.assertEqual(set(permits), {"F001", "F002"})
        self.assertNotEqual(permits["F001"].run_id, permits["F002"].run_id)
        for key, permit in permits.items():
            self.assertEqual(permit.task_id, key)
            self.assertEqual(permit.execution_mode, "local")
        self.assertEqual(managed.git(self.root, "rev-parse", "HEAD"), self.start)
        tip = managed.git(self.root, "rev-parse", "verrun/pilot")
        self.out.truncate(0)
        self.out.seek(0)
        self.assertEqual(app.main(["status"], self.root), 0)
        self.assertIn(f"Last recorded delivery · Pilot · verrun/pilot at {tip[:12]}", self.out.getvalue())
        self.assertIn("report verrun/pilot", self.out.getvalue())

    def test_plan_permissions_expire_on_interrupt_and_cannot_be_recovered_from_disk(self):
        def interrupt(flow, stage):
            raise KeyboardInterrupt

        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=["yes", ""]) as ask:
            with patch.object(app.Workflow, "implement", interrupt):
                self.assertEqual(app.main(self.start_args, self.root), 130, self.out.getvalue())
            before = self.calls.copy()
            self.assertEqual(app.main(["resume", "Pilot"], self.root), app.STOPPED, self.out.getvalue())
        self.assertEqual(ask.call_count, 2)
        self.assertIn("Continue the saved feature", ask.call_args.args[0])
        self.assertEqual(self.calls, before)
        self.assertEqual(self.current_receipt()["integrated"], 0)

    def test_a_blanket_permission_saves_the_plan_without_running_either_part(self):
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", return_value="build all") as answer:
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED)
        answer.assert_called_once()
        self.assertNotIn("build all", answer.call_args.args[0])
        self.assertEqual(self.current_receipt()["stage"], "PAUSED")
        self.assertFalse(self.calls)

    def test_scheduled_approval_disables_the_build_all_choice(self):
        path = self.root / self.local
        path.write_text(path.read_text().replace('profile = "flow"', 'profile = "standard"'))
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", return_value="build all") as answer:
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED)
        self.assertNotIn("build all", answer.call_args.args[0])
        self.assertFalse(self.calls)

    def test_ctrl_c_at_combined_prompt_keeps_a_named_plan_and_no_consent(self):
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=[KeyboardInterrupt, "no"]) as ask:
            self.assertEqual(app.main(self.start_args, self.root), 130)
            saved = self.current_receipt()
            self.assertEqual((saved["stage"], saved["title"]), ("PAUSED", "Pilot"))
            self.assertEqual(app.main(["resume", "Pilot"], self.root), app.STOPPED)
        self.assertEqual(ask.call_count, 2)
        self.assertIn("Continue the saved feature", ask.call_args.args[0])
        self.assertEqual(self.current_receipt()["pin"], saved["pin"])
        self.assertFalse(self.calls)

    def test_second_part_does_not_inherit_consent_after_private_role_change(self):
        from verrun.features import local_checks
        original = local_checks.PartChecks.bind

        def replace_role(checks, batch, key, auto):
            if key == "F002":
                path = batch.root / ".verrun/verrun.local.toml"
                path.write_text(path.read_text().replace('"high"', '"medium"'))
            original(checks, batch, key, auto)

        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=["y"]), \
                patch.object(local_checks.PartChecks, "bind", replace_role), \
                self.assertRaisesRegex(Blocked, "settings changed"):
            app.main(self.start_args, self.root)
        self.assertEqual(self.current_receipt()["integrated"], 1)
        self.assertEqual({key for key, _ in self.calls}, {"F001"})

    def current_receipt(self):
        key, = private.unfinished(self.root)
        return receipts.read(self.root / ".verrun/local", key)

    def test_interrupt_at_second_permission_resumes_from_title_without_replaying_first_part(self):
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=["y", KeyboardInterrupt, "y"]) as ask:
            self.assertEqual(app.main(self.start_args, self.root), 130, self.out.getvalue())
            saved = self.current_receipt()
            self.assertEqual(saved["integrated"], 1)
            self.assertNotIn("resume F002 --auto", self.out.getvalue())
            self.assertNotIn("Inspect the clone", self.out.getvalue())
            self.assertIn("feature --resume verrun/pilot", self.out.getvalue())
            self.assertEqual({key for key, _ in self.calls}, {"F001"})
            self.calls.clear()
            self.assertEqual(app.main(["resume", "Pilot"], self.root), 0, self.out.getvalue())
        self.assertEqual(ask.call_count, 3)
        self.assertIn("F002 only", ask.call_args.args[0])
        self.assertNotIn("build all", ask.call_args.args[0])
        self.assertEqual({key for key, _ in self.calls}, {"F002"})
        item = receipts.read(self.root / ".verrun/local", saved["id"])
        self.assertEqual(item["pin"], saved["pin"])
        self.assertEqual(item["parts"][0]["commit"], saved["parts"][0]["commit"])
        self.assertEqual(item["tip"], managed.git(self.root, "rev-parse", "verrun/pilot"))

    def test_one_report_shows_extra_build_questions_even_after_a_restart(self):
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=["y", KeyboardInterrupt, "y"]):
            self.assertEqual(app.main(self.start_args, self.root), 130)
            receipt = self.current_receipt()
            self.assertEqual(receipt["separate_build_questions"], 1)
            self.assertNotIn("REPORT.md", self.out.getvalue())
            self.assertEqual(app.main(["resume", "Pilot"], self.root), 0)

        report = Path(".verrun/local/features") / receipt["id"] / "REPORT.md"
        self.assertIn(str(report), self.out.getvalue())
        text = (self.root / report).read_text()
        self.assertIn("Separate build questions after plan confirmation · 1", text)
        for part in ("F001", "F002"):
            self.assertIn(f"({part}/Specification.txt)", text)
        item = receipts.read(self.root / ".verrun/local", receipt["id"])
        self.assertEqual(item.pop("separate_build_questions"), 1)
        self.assertNotIn("Separate build questions", receipts.markdown(item))

    def test_original_checkout_shows_the_part_waiting_for_permission_and_then_its_stage(self):
        observed = []

        def answer(question):
            if "Allow build checks" in question and "F002" in question and "Start this plan" not in question:
                item = self.current_receipt()
                part = item["parts"][item["integrated"]]
                self.assertIn(part["id"] + " · waiting for build permission", receipts.entry(item)["now"])
                message = "\n".join(receipts.summary(item))
                self.assertIn("original terminal", message)
                self.assertNotIn("--resume", message)
                observed.append(part["id"])
                return "no"
            return "yes"

        def precheck(*args, **kwargs):
            self.assertIn("F001 · checking the project", receipts.entry(self.current_receipt())["now"])
            observed.append("precheck")
            return True

        def invoke(*args, **kwargs):
            item = self.current_receipt()
            if not self.calls:
                self.assertIn("F001 · refining", receipts.entry(item)["now"])
                self.assertIn("At last checkpoint", "\n".join(receipts.summary(item)))
                observed.append("refining")
            if item["parts"][0]["stage"] == "IMPLEMENTATION":
                self.assertIn("F001 · implementation", receipts.entry(item)["now"])
                observed.append("implementation")
            return self.invoke(*args, **kwargs)

        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(app, "both_streams_terminal", return_value=True), \
                patch.object(app.precheck, "gate", side_effect=precheck), \
                patch.object(app, "terminal_answer", side_effect=answer), \
                patch.object(providers.Providers, "invoke", side_effect=invoke):
            self.assertEqual(app.main(self.start_args, self.root), app.STOPPED, self.out.getvalue())
        self.assertEqual(observed, ["precheck", "refining", "implementation", "F002"])
        stopped = self.current_receipt()
        self.assertEqual((stopped["stage"], stopped["integrated"]), ("PAUSED", 1))
        self.assertIn("feature --resume", "\n".join(receipts.summary(stopped)))
        self.assertNotIn("activity", stopped["parts"][1])
        self.assertFalse(any(key == "F002" for key, _ in self.calls))

    def test_only_build_activity_can_precede_resume_of_an_interrupted_part(self):
        for stage in ("PAUSED", "BLOCKED"):
            self.assertTrue(receipts.valid_activity(stage, "BUILD_PERMISSION"))
            self.assertTrue(receipts.valid_activity(stage, "PRECHECK"))
            self.assertFalse(receipts.valid_activity(stage, "IMPLEMENTATION"))
        self.assertFalse(receipts.valid_activity("COMPLETED", "BUILD_PERMISSION"))
        self.assertFalse(receipts.valid_activity("IMPLEMENTATION", "\x1b[31m"))
        self.assertFalse(receipts.valid_activity("BACKLOG", []))

    def test_resumed_part_shows_final_checks_without_inviting_a_second_run(self):
        self.plan.write_text(json.dumps({"version": 1, "requirements": ["R1"], "parts": [fixture.part(1)]}))
        self.approve = True
        implement, integrated = app.Workflow.implement, together.run
        observed = []

        def interrupt(flow, stage):
            if stage == "GREEN_VERIFICATION":
                raise KeyboardInterrupt
            return implement(flow, stage)

        def check(*args, **kwargs):
            text = "\n".join(receipts.summary(self.current_receipt()))
            self.assertIn("1/1 parts · final checks pending", text)
            self.assertIn("original terminal", text)
            self.assertNotIn("--resume", text)
            self.assertNotIn("Continue from this checkout", text)
            observed.append("checking")
            return integrated(*args, **kwargs)

        with patch.object(isolated_java, "needs_local_builds", return_value=True):
            with patch.object(app.Workflow, "implement", interrupt):
                self.assertEqual(app.main(self.start_args, self.root), 130, self.out.getvalue())
            with patch.object(together, "run", check):
                self.assertEqual(app.main(["feature", "--resume", "Pilot"], self.root), 0, self.out.getvalue())
        self.assertEqual(observed, ["checking"])

    def test_preserve_plan_and_build_question_agree_on_launch_and_resume(self):
        plan = {"requirements": [{"id": "R1", "text": "Keep behavior"}], "assumptions": [],
                "scaffold": None, "parts": [composition.part(1), composition.part(2)]}
        with patch.object(isolated_java, "needs_local_builds", return_value=True), \
                patch.object(funnel, "_call", return_value=plan) as compose:
            for args in (["refactor", composition.BRIEF, "--name", "Reader"], ["resume", "Reader"]):
                self.prompts.clear()
                self.assertEqual(app.main(args, self.root), app.STOPPED, self.out.getvalue())
                self.assertIn("PRESERVE for every part", self.prompts[-1])
                self.assertTrue(self.prompts[-1].startswith("Reader\n2 parts"))
                self.assertIn("verrun/reader", self.prompts[-1])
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
        self.approve = True  # Grant the plan and first build, then fail the independent readiness check.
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
