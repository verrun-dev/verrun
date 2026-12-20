"""Codex prompt and stream translation."""

from . import format_flags, objects, structured
from ..provider_contract import AgentResult, requested_effort


class CodexCli:
    default_effort = "high"  # what a role that names no effort is run at

    def command(self, executable, arguments, profile, schema):
        flags = format_flags("codex")
        return [executable, *arguments, "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--model", profile["model"], "-c", 'forced_login_method="chatgpt"',
                "-c", 'cli_auth_credentials_store="auto"', "-c", 'approval_policy="never"',
                "-c", 'model_provider="openai"', "-c", 'web_search="disabled"',
                "--disable", "fast_mode", "--disable", "ultrafast_mode",
                "-c", f'model_reasoning_effort="{requested_effort(profile, self)}"',
                flags["output"], flags["schema"], str(schema), "-"]

    def prompt(self, text):
        return text

    def parse(self, result, requested_model):
        message, model, usage, session, error = None, None, {}, None, None
        for event in objects(result.stdout):
            kind = event.get("type")
            if kind == "thread.started":
                session = event.get("thread_id")
                model = event.get("model")
            if kind == "turn.completed":
                usage = event.get("usage", {})
            if kind == "item.completed" and event.get("item", {}).get("type") == "agent_message":
                message = structured(event["item"].get("text"))
            if kind in {"error", "turn.failed"}:
                error = str(event.get("error", event.get("message", "")))
        return AgentResult(result, message, model, usage, session, error if result.code or not message else None)
