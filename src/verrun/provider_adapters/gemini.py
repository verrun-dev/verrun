"""Antigravity prompt and stream translation."""
import json

from . import format_flags, objects, structured
from ..provider_contract import AgentResult


class AntigravityCli:
    default_effort = None  # agy is sent an effort only when the role names one: the model name carries the level

    settings = {
        "modelProvider": "", "gcp": {}, "useG1Credits": False, "allowNonWorkspaceAccess": False,
        "agentMode": "plan", "toolPermission": "request-review", "enableTerminalSandbox": True,
        "permissions": {"allow": [], "ask": [],
                        "deny": ["command(*)", "unsandboxed(*)", "mcp(*)", "write_file(*)", "read_url(*)"]},
    }

    def command(self, executable, arguments, profile, schema):
        flags = format_flags("gemini")
        command = [executable, *arguments, flags["input"], "stream-json", flags["output"], "stream-json",
                   "--mode", "plan", "--sandbox", "--disable-slash-commands", "--settings",
                   json.dumps(self.settings), "--model", profile["model"], flags["schema"], str(schema),
                   "--log-file", str(schema.parent / "antigravity.log")]
        if "effort" in profile:
            command.extend(["--effort", profile["effort"]])
        return command

    def prompt(self, text):
        return json.dumps({"event": "user", "message": {"content": text}}) + "\n"

    def parse(self, result, requested_model):
        start, end = {}, {}
        for event in objects(result.stdout):
            if event.get("event") == "init":
                start = event.get("init", {})
            if event.get("event") == "result":
                end = event.get("result", event)
        status = end.get("status")
        error = (end.get("error") or f"Unsuccessful or missing result: {status}") if status != "SUCCESS" else None
        # agy can finish successfully but give no answer after the sandbox refused a read.
        # Only the final result counts. Never copy tool arguments or paths into the error.
        denied = end.get("denied_actions")
        if (not error and result.code == 0 and end.get("response") == "" and end.get("structured_output") is None
                and isinstance(denied, list)
                and any(isinstance(item, dict) and item.get("action") == "read_file" for item in denied)):
            error = "Permission denied reading a file"
        return AgentResult(result, structured(end.get("structured_output")) or structured(end.get("response")),
                           start.get("model"), end.get("usage", {}), end.get("conversation_id"), error)
