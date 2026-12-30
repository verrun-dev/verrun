"""Checkout profiles use the same policy as task approvals, without running a task."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app, onboarding
from verrun.core import Blocked, load_config
from verrun.policy import approval_points
from verrun.providers import Providers


class ProfileCommandTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.shared = self.root / ".verrun/verrun.toml"
        self.local = self.shared.with_name("verrun.local.toml")
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("no models")))

    def command(self, *args):
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(app.main(["config", *args], self.root), 0, out.getvalue())
        return out.getvalue()

    def test_discoverable_read_only_summary_and_reset_with_no_override(self):
        self.assertIn("config profile", self.command())
        summary = self.command("profile")
        for word in ("project defaults", "flow", "standard", "strict", "team", "fast", "--pipeline"):
            self.assertIn(word, summary)
        self.command("profile", "team")
        self.assertFalse(self.local.exists())

    def test_round_trip_keeps_other_settings_and_no_empty_table(self):
        shared = self.shared.read_bytes()
        original = '# keep this\n[verrun]\nsubscription_confirmed = true\nclaude_authorized = false\n'
        self.local.write_text(original)
        for name, points in (("flow", ()), ("standard", ("final",)), ("strict", ("scope", "plan", "final"))):
            text = self.command("profile", name)
            self.assertIn(f"Profile  {name}", text)
            cfg = load_config(self.shared)
            self.assertEqual(approval_points.required_points(cfg), points)
            self.assertEqual(approval_points.gates(cfg).base, name)
            self.assertIn(original, self.local.read_text())
            with patch.object(onboarding, "save_local", side_effect=AssertionError("unchanged")):
                self.command("profile", name)
        self.assertIn("project defaults", self.command("profile", "team"))
        self.assertNotIn("strictness", load_config(self.shared))
        self.assertEqual(tomllib.loads(self.local.read_text()), tomllib.loads(original))
        self.assertEqual(self.shared.read_bytes(), shared)

    def test_project_points_apply_even_on_flow_and_filter_pipelines(self):
        self.shared.write_text(self.shared.read_text() + '\n[verrun]\nask_at = ["plan"]\n')
        summary = self.command("profile", "flow")
        self.assertIn("Approvals with --auto  plan", summary)
        self.assertNotIn("fast", summary)
        self.assertIn("standard", summary)
        self.assertIn("plan, final", self.command("profile", "standard"))

    def test_personal_profile_cannot_lower_the_shared_minimum(self):
        self.shared.write_text(self.shared.read_text() + '\n[strictness]\nprofile = "standard"\n')
        self.assertRegex(self.command("profile"), r"flow +unavailable")
        with self.assertRaisesRegex(Blocked, "lower"):
            self.command("profile", "flow")
        self.assertFalse(self.local.exists())
        self.command("profile", "strict")
        self.assertIn("Profile  standard", self.command("profile", "team"))

    def test_can_return_to_team_after_it_tightens_its_rules(self):
        self.command("profile", "flow")
        self.shared.write_text(self.shared.read_text() + '\n[strictness]\nprofile = "strict"\n')
        with self.assertRaisesRegex(Blocked, "lower"):
            load_config(self.shared)
        self.assertIn("Profile  strict", self.command("profile", "team"))
        self.assertNotIn("strictness", tomllib.loads(self.local.read_text()))

    def test_session_only_project_explains_cross_provider_requirement(self):
        self.local.write_text('[pipelines.fast]\nindependence = "session"\n'
                             '[pipelines.standard]\nindependence = "session"\n')
        summary = self.command("profile")
        self.assertRegex(summary, r"standard +unavailable")
        self.assertRegex(summary, r"strict +unavailable")
        before = self.local.read_bytes()
        with self.assertRaisesRegex(Blocked, "No pipeline"):
            self.command("profile", "strict")
        self.assertEqual(self.local.read_bytes(), before)
        self.assertIn("Profile  flow", self.command("profile", "flow"))

    def test_strict_explains_missing_permission_to_write_a_changelog(self):
        self.assertIn("allow CHANGELOG.md", self.command("profile", "strict"))
        self.assertNotIn("allow CHANGELOG.md", self.command("profile", "flow"))
        self.assertFalse(load_config(self.shared)["verrun"].get("subscription_confirmed"))
        self.assertFalse(load_config(self.shared)["verrun"].get("claude_authorized"))

    def test_manual_overrides_are_shown_and_never_dropped(self):
        original = '[strictness]\nprofile = "flow"\napprovals = "guided"\n'
        self.local.write_text(original)
        summary = self.command("profile")
        self.assertIn("custom", summary)
        self.assertIn("Approvals with --auto  final", summary)
        for arg in ("team", "strict"):
            with self.assertRaisesRegex(Blocked, "verrun.local.toml"):
                self.command("profile", arg)
        self.assertEqual(self.local.read_text(), original)

    def test_reset_does_not_mistake_string_content_for_a_header(self):
        display = '[display]\nlabel = """hello\n[strictness]\nbye"""\n'
        self.local.write_text(display + '[strictness] # personal\nprofile = "flow"\n')
        self.command("profile", "team")
        self.assertIn(display, self.local.read_text())
        self.assertIn("# personal", self.local.read_text())
        self.assertNotIn("strictness", load_config(self.shared))

    def test_invalid_input_and_concurrent_changes_never_overwrite_settings(self):
        for args in (("normal",), ("flow", "strict")):
            with self.assertRaisesRegex(Blocked, "config profile"):
                self.command("profile", *args)
        self.assertFalse(self.local.exists())
        save = onboarding.save_local

        def concurrent_change(*args, **kwargs):
            self.shared.write_text(self.shared.read_text() + "\n# edited during selection\n")
            save(*args, **kwargs)

        with patch.object(onboarding, "save_local", concurrent_change), self.assertRaisesRegex(Blocked, "changed"):
            self.command("profile", "flow")
        self.assertFalse(self.local.exists())
