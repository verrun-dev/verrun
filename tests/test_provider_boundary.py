"""Adapters may change their wire format without owning authorization, or running project code."""
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import providers
from verrun.core import Blocked, load_config
from verrun.rules import guarded_sources


class ProviderBoundaryTest(unittest.TestCase):
    def test_command_and_output_translation_are_separate_and_still_covered_by_approvals(self):
        for name in ("codex", "claude", "gemini"):
            adapter = providers.ADAPTERS[name]
            for operation in ("command", "parse", "prompt"):
                self.assertEqual(getattr(adapter, operation).__module__, f"verrun.provider_adapters.{name}")
            self.assertIn(f"provider_adapters/{name}.py", guarded_sources())

    def test_transport_flags_are_data_and_cannot_change_the_permission_mode(self):
        from verrun.provider_adapters import FORMAT_FILE, format_flags
        normal = tomllib.loads(FORMAT_FILE.read_text())
        self.assertEqual(format_flags("claude")["schema"], "--json-schema")
        with patch("verrun.provider_adapters.FORMAT_FILE", Path(self.enterContext(
                tempfile.TemporaryDirectory())) / "cli.toml") as path:
            for value in ("--dangerously-skip-permissions", "--model", "--schema --allow", "--output"):
                path.write_text('[claude]\noutput = "--output-format"\nschema = "' + value + '"\n')
                with self.assertRaises(Blocked):
                    format_flags("claude")
            path.write_text('[claude]\noutput = "--output-format"\nschema = "--output-schema"\n')
            self.assertEqual(format_flags("claude")["schema"], "--output-schema")
        self.assertEqual(normal["claude"], format_flags("claude"))

    def test_an_adapter_alone_cannot_register_a_project_selected_provider(self):
        source = (ROOT / ".verrun/verrun.toml").read_text()
        with tempfile.TemporaryDirectory() as folder, patch.dict(providers.ADAPTERS, {"surprise": object()}):
            path = Path(folder) / "verrun.toml"
            path.write_text(source + '\n[providers.surprise]\nexecutable = "tool"\n')
            with self.assertRaisesRegex(Blocked, "Unsupported provider"):
                load_config(path)

    def test_consent_precedes_adapter_commands_and_probes(self):
        config = load_config(ROOT / ".verrun/verrun.toml", include_local=False)
        for name in ("codex", "claude", "gemini"):
            with patch.object(providers.ADAPTERS[name], "command") as command, patch.object(
                    providers.ADAPTERS[name], "check") as check:
                with self.assertRaisesRegex(Blocked, "subscription"):
                    providers.Providers(config).invoke("developer", {"provider": name}, "", ROOT, None)
                command.assert_not_called()
                check.assert_not_called()
