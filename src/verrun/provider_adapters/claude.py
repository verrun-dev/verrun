"""Claude prompt and stream translation."""
import json

from . import format_flags, objects, structured
from ..provider_contract import AgentResult, requested_effort


class ClaudeCli:
    default_effort = "high"  # what a role that names no effort is run at

    settings = {
        "forceLoginMethod": "claudeai", "fastMode": False, "alwaysThinkingEnabled": True,
        "disableAllHooks": True, "disableClaudeAiConnectors": True, "autoMemoryEnabled": False,
    }

    def command(self, executable, arguments, profile, schema):
        flags = format_flags("claude")
        return [executable, *arguments, "--restricted", "--no-session-persistence", "--strict-mcp-config",
                "--disable-slash-commands", "--no-chrome", "--permission-mode", "plan",
                "--permission-prompts", "none", "--tools", "Read,Grep,Glob",
                "--settings", json.dumps(self.settings), "--model", profile["model"], "--effort",
                requested_effort(profile, self), flags["output"], "stream-json", "--verbose",
                flags["schema"], schema.read_text()]

    def prompt(self, text):
        return text

    def parse(self, result, requested_model):
        event = next((e for e in reversed(list(objects(result.stdout))) if e.get("type") == "result"), {})
        models = event.get("modelUsage", {})
        observed = requested_model if requested_model in models else next(iter(models), None)
        error = str(event.get("errors") or event.get("result") or event.get("subtype")) if event.get("is_error") else None
        return AgentResult(result, structured(event.get("structured_output")) or structured(event.get("result")),
                           observed, event.get("usage", {}), event.get("session_id"), error)
