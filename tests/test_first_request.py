"""First use at a terminal continues the same parsed request only after successful setup."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_check
import test_setup_consent as consent
from verrun import main as app
from verrun import onboarding
from verrun.core import Blocked
from verrun.providers import Providers


class FirstRequest(test_check.Check):
    def setUp(self):
        super().setUp()
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.tty = self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.ci = self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.answer = self.enterContext(patch("builtins.input", return_value="y"))
        self.start = self.enterContext(patch.object(app, "start", return_value=0))
        self.configure = self.enterContext(patch.object(app, "setup", side_effect=self.setup_project))
        self.enterContext(patch.object(app.check, "run", side_effect=AssertionError("duplicate build")))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("live model")))
        self.personal = self.settings.with_name("verrun.local.toml")

    def setup_project(self, root, cfg, **kwargs):
        self.personal.write_text("[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n")
        return 0

    def setup_with_missing_display_tool(self, *answers, available=("codex", "claude", "gemini")):
        machine = consent.machine(*available)
        machine["recommended"]["glow"] = None
        machine["install_hint"] = "brew install glow"
        self.enterContext(patch.object(onboarding, "survey", return_value=machine))
        self.enterContext(patch.object(onboarding, "sign_in_status", side_effect=AssertionError("live CLI")))
        self.configure.side_effect = lambda *a, **kw: onboarding.setup(
            *a, **kw, which=lambda name: f"/bin/{name}", run=lambda *a: self.fail("unexpected install"))
        self.answer.side_effect = owner = consent.Owner(self, answers)
        return owner

    def test_first_request_shows_unchanged_roles_and_asks_for_each_permission(self):
        self.personal.write_text(onboarding.starter_text(self.root))
        owner = self.setup_with_missing_display_tool(
            ("Run", "yes"), (consent.SUBSCRIPTION, "yes"),
            (consent.CLAUDE, "yes"), (consent.WRITE, "yes"))
        self.assertEqual(app.main(["feature", "Check totals"], self.root), 0)
        self.assertEqual(owner.script, [])
        self.start.assert_called_once()
        self.assertIn("Project providers & roles", self.out.getvalue())
        self.assertIn("refiner", self.out.getvalue())
        self.assertIn("choose providers", self.out.getvalue())
        self.assertIn("[y/N/b]", owner.asked[1])
        self.assertNotIn("brew install", self.out.getvalue())
        self.assertNotIn("Describe your change", self.out.getvalue())
        self.assertNotIn("ready to check", self.out.getvalue())
        self.assertEqual(self.out.getvalue().count("Setup complete"), 1)
        self.assertIn("Continuing your original request", self.out.getvalue())

    def test_back_chooses_providers_before_any_consent_and_recomputes_required_permissions(self):
        owner = self.setup_with_missing_display_tool(
            ("Run", "yes"), (consent.SUBSCRIPTION, "b"), (consent.PROVIDERS, "codex"),
            (consent.SUBSCRIPTION, "yes"), (consent.WRITE, "yes"))
        self.assertEqual(app.main(["refactor", "Extract query"], self.root), 0)
        self.assertEqual(owner.script, [])
        saved = onboarding.load_config(self.settings)
        self.assertEqual(onboarding.used_providers(saved), ["codex"])
        self.assertFalse(saved["verrun"].get("claude_authorized"))
        self.start.assert_called_once()

    def test_missing_assigned_provider_still_requires_a_selection_before_moving_roles(self):
        owner = self.setup_with_missing_display_tool(
            ("Run", "yes"), (consent.PROVIDERS, "all"), (consent.SUBSCRIPTION, "yes"),
            (consent.WRITE, "yes"), available=("codex",))
        self.assertEqual(app.main(["feature", "Check totals"], self.root), 0)
        self.assertEqual(owner.script, [])
        self.assertEqual(onboarding.used_providers(onboarding.load_config(self.settings)), ["codex"])
        self.start.assert_called_once()

    def test_enter_at_subscription_or_interrupted_input_grants_no_permission(self):
        for answer, code in (("", 1), (EOFError(), 130)):
            with self.subTest(answer=answer):
                script = [("Run", "yes"), (consent.SUBSCRIPTION, answer)]
                if not answer:
                    script.append((consent.CLAUDE, ""))
                owner = self.setup_with_missing_display_tool(*script)
                self.assertEqual(app.main(["feature", "Check totals"], self.root), code)
                self.assertEqual(owner.script, [])
                self.assertFalse(self.personal.exists())
                self.start.assert_not_called()

    def test_refactor_stops_if_owner_declines_to_save_permissions(self):
        owner = self.setup_with_missing_display_tool(
            ("Run", "yes"), (consent.SUBSCRIPTION, "yes"),
            (consent.CLAUDE, "yes"), (consent.WRITE, "no"))
        self.assertEqual(app.main(["refactor", "Extract query"], self.root), 1)
        self.assertEqual(owner.script, [])
        self.assertFalse(self.personal.exists())
        self.start.assert_not_called()

    def test_standalone_setup_still_offers_install_and_viewer(self):
        owner = self.setup_with_missing_display_tool(
            (consent.PROVIDERS, ""), (consent.SUBSCRIPTION, "yes"), (consent.CLAUDE, "yes"),
            (consent.WRITE, "yes"), ("Run this install command now?", "no"), (consent.VIEWER, ""))
        self.assertEqual(app.main(["setup"], self.root), 0)
        self.assertEqual(owner.script, [])
        self.assertIn("ready to check", self.out.getvalue())
        self.assertIn("Describe your change", self.out.getvalue())

    def test_fresh_clone_uses_setup_and_continues_with_the_file_as_read(self):
        request = self.root / "SPEC.md"
        request.write_text("Keep totals stable")
        def answer(prompt):
            request.write_text("Change the entire contract instead")
            return "yes"
        self.answer.side_effect = answer
        self.assertEqual(app.main(["refactor", str(request)], self.root), 0)
        self.configure.assert_called_once()
        self.start.assert_called_once()
        args = self.start.call_args.args[4]
        self.assertEqual((args.kind, args.description, args.auto), ("refactor", "Keep totals stable", True))
        self.assertIn("Continuing your original request", self.out.getvalue())

    def test_init_chains_setup_once_and_does_not_offer_an_extra_build(self):
        content = self.settings.read_bytes()
        self.settings.unlink()
        def init(root, engine, **kwargs):
            self.settings.write_bytes(content)
            return 0
        with patch.object(app.initialize, "init", side_effect=init), \
                patch.object(app.initialize, "continue_to_setup", return_value=True):
            self.assertEqual(app.main(["feature", "Check totals"], self.root), 0)
        self.assertEqual(self.answer.call_count, 1)
        self.configure.assert_called_once()
        self.assertTrue(self.configure.call_args.kwargs["first_request"])
        self.start.assert_called_once()

    def test_large_first_request_waits_for_committed_settings_and_keeps_the_same_request(self):
        self.git("rm", "--cached", ".verrun/verrun.toml")
        self.git("commit", "-qm", "start before configuration")
        content = self.settings.read_bytes()
        self.settings.unlink()
        def init(*args, **kwargs):
            self.settings.write_bytes(content)
            return 0
        def answer(prompt):
            if "git commit --only" in self.out.getvalue():
                self.git("add", "--", ".verrun/verrun.toml")
                self.git("commit", "-qm", "owner accepted shared settings")
            return "yes"
        self.answer.side_effect = answer
        with patch.object(app.initialize, "init", side_effect=init), \
                patch.object(app.initialize, "continue_to_setup", return_value=True), \
                patch.object(app, "terminal_answer", return_value="n") as planning:
            with self.assertRaisesRegex(Blocked, "Declined"):
                app.main(["feature", "Change 60 files"], self.root)
        self.assertEqual(self.answer.call_count, 2)
        self.assertIn("read-only copy", planning.call_args.args[0])
        self.assertEqual(self.git("ls-files", "--", ".verrun/verrun.local.toml"), "")
        self.assertFalse((self.root / ".verrun/local/tasks").exists())

    def test_decline_and_interrupt_leave_no_registration_or_settings(self):
        self.settings.unlink()
        for response, code in (("", 1), (EOFError(), 130)):
            self.answer.side_effect = [response]
            self.assertEqual(app.main(["feature", "Check totals"], self.root), code)
            self.assertFalse(self.settings.exists())
            self.assertFalse(self.personal.exists())
            self.assertFalse((self.root / ".verrun/local/tasks").exists())
        self.start.assert_not_called()

    def test_failed_setup_or_missing_permission_does_not_start_a_task(self):
        self.configure.side_effect = None
        self.configure.return_value = 1
        self.assertEqual(app.main(["feature", "Check totals"], self.root), 1)
        self.configure.return_value = 0
        with self.assertRaisesRegex(Blocked, "No task registered"):
            app.main(["feature", "Check totals"], self.root)
        self.assertFalse((self.root / ".verrun/local/tasks").exists())
        self.start.assert_not_called()

    def test_ci_scripts_previews_chained_requests_and_new_do_not_trigger_setup(self):
        self.settings.unlink()
        for argv, terminal, ci, chained in ((["feature", "x"], False, False, False),
                                             (["feature", "x"], True, True, False),
                                             (["feature", "x"], True, False, True),
                                             (["feature", "x", "--non-interactive"], True, False, False),
                                             (["feature", "--plan", "plan.json"], True, False, False),
                                             (["feature", "--resume"], True, False, False),
                                             (["new", "x"], True, False, False)):
            self.tty.return_value, self.ci.return_value = terminal, ci
            with self.subTest(argv=argv), self.assertRaisesRegex(Blocked, "not set up"):
                app.main(argv, self.root, chained=chained)
        self.answer.assert_not_called()

    def test_private_planning_requires_committed_settings_before_consent_or_calls(self):
        self.git("rm", "--cached", ".verrun/verrun.toml")
        self.git("commit", "-qm", "leave config untracked")
        with self.assertRaisesRegex(Blocked, "committed project settings"):
            app.main(["feature", "Change 60 files", "--subscription-only"], self.root)
        self.answer.assert_not_called()
        self.start.assert_not_called()

    def test_interrupt_after_init_does_not_hide_setup_on_repeat(self):
        self.personal.write_text(app.initialize.starter_text(self.root))
        self.answer.side_effect = ["", "yes"]
        self.assertEqual(app.main(["refactor", "Separate the query"], self.root), 1)
        self.assertIn("setup", self.answer.call_args.args[0])
        self.configure.assert_not_called()
        self.start.assert_not_called()
        self.assertEqual(app.main(["refactor", "Separate the query"], self.root), 0)
        self.configure.assert_called_once()
        self.start.assert_called_once()

    def test_satisfied_setup_only_waits_for_uncommitted_settings_for_a_plan(self):
        self.setup_project(self.root, None)
        self.git("rm", "--cached", ".verrun/verrun.toml", ".verrun/.gitignore")
        self.personal.with_name(".gitignore").unlink()
        (self.root / ".gitignore").write_text(".verrun/local/\n.verrun/verrun.local.toml\n")
        self.git("add", ".gitignore")
        self.git("commit", "-qm", "ignore personal files from the root")
        initial = self.git("status", "--porcelain")
        self.answer.return_value = ""
        request = ["feature", "Change 60 files"]
        self.assertEqual(app.main(request, self.root), 1)
        self.assertEqual(self.git("status", "--porcelain"), initial)
        self.assertIn("git add -- .verrun/verrun.toml\n", self.out.getvalue())
        self.assertNotIn(".verrun/.gitignore", self.out.getvalue())
        self.assertNotIn("git add -- .verrun/verrun.local.toml", self.out.getvalue())
        self.assertEqual(app.main(["feature", "Check totals"], self.root), 0)
        self.assertEqual(self.answer.call_count, 1)

        def commit(prompt):
            self.assertIn("Continue after committing", prompt)
            self.git("add", "--", ".verrun/verrun.toml")
            self.git("commit", "-qm", "reviewed build settings")
            return "yes"

        self.answer.side_effect = commit
        with patch.object(app, "terminal_answer", return_value="n") as planning:
            for _ in range(2):
                with self.assertRaisesRegex(Blocked, "Declined"):
                    app.main(request, self.root)
        self.assertEqual(self.answer.call_count, 2)
        self.assertEqual(planning.call_count, 2)
        self.configure.assert_not_called()

    def test_starter_respects_per_command_permission_and_noninteractive_settings(self):
        self.personal.write_text(app.initialize.starter_text(self.root))
        self.assertEqual(app.main(["feature", "Check totals", "--subscription-only"], self.root), 0)
        self.personal.write_text("[verrun]\ninteractive = false\n")
        with self.assertRaisesRegex(Blocked, "interactive terminal"):
            app.main(["feature", "Change 60 files"], self.root)
        self.answer.assert_not_called()
        self.configure.assert_not_called()


if __name__ == "__main__":
    unittest.main()
