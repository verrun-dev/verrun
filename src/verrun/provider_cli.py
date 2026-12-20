"""Official CLI argument, prompt, stream and response formats."""
import json

from .provider_contract import AgentResult, requested_effort


def tool_activity(line):
    try:
        event = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(event, dict):
        return None
    if event.get("event") == "step_update":
        step = event.get("step_update", {})
        name, status = step.get("tool_name"), step.get("state")
        if name and status in {"ACTIVE", "DONE", "ERROR"}:
            return f"{name}: {status}"
    if event.get("type") in {"item.started", "item.completed"}:
        item = event.get("item", {}).get("type")
        if item in {"command_execution", "file_change", "mcp_tool_call"}:
            return f"{item}: {event['type'].split('.')[-1]}"
    if event.get("type") == "assistant":
        names = [block.get("name", "") for block in event.get("message", {}).get("content", [])
                 if block.get("type") == "tool_use"]
        if names:
            return "tools: " + ", ".join(names)
    return None


def objects(stdout):
    for line in stdout.splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def structured(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


class CodexCli:
    default_effort = "high"  # what a role that names no effort is run at

    def command(self, executable, arguments, profile, schema):
        return [executable, *arguments, "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--model", profile["model"], "-c", 'forced_login_method="chatgpt"',
                "-c", 'cli_auth_credentials_store="auto"', "-c", 'approval_policy="never"',
                "-c", 'model_provider="openai"', "-c", 'web_search="disabled"',
                "--disable", "fast_mode", "--disable", "ultrafast_mode",
                "-c", f'model_reasoning_effort="{requested_effort(profile, self)}"',
                "--json", "--output-schema", str(schema), "-"]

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


class ClaudeCli:
    default_effort = "high"  # what a role that names no effort is run at

    settings = {
        "forceLoginMethod": "claudeai", "fastMode": False, "alwaysThinkingEnabled": True,
        "disableAllHooks": True, "disableClaudeAiConnectors": True, "autoMemoryEnabled": False,
    }

    def command(self, executable, arguments, profile, schema):
        return [executable, *arguments, "--restricted", "--no-session-persistence", "--strict-mcp-config",
                "--disable-slash-commands", "--no-chrome", "--permission-mode", "plan",
                "--permission-prompts", "none", "--tools", "Read,Grep,Glob",
                "--settings", json.dumps(self.settings), "--model", profile["model"], "--effort",
                requested_effort(profile, self), "--output-format", "stream-json", "--verbose", "--json-schema", schema.read_text()]

    def prompt(self, text):
        return text

    def parse(self, result, requested_model):
        event = next((e for e in reversed(list(objects(result.stdout))) if e.get("type") == "result"), {})
        models = event.get("modelUsage", {})
        observed = requested_model if requested_model in models else next(iter(models), None)
        error = str(event.get("errors") or event.get("result") or event.get("subtype")) if event.get("is_error") else None
        return AgentResult(result, structured(event.get("structured_output")) or structured(event.get("result")),
                           observed, event.get("usage", {}), event.get("session_id"), error)


class AntigravityCli:
    default_effort = None  # agy is sent an effort only when the role names one: the model name carries the level

    settings = {
        "modelProvider": "", "gcp": {}, "useG1Credits": False, "allowNonWorkspaceAccess": False,
        "agentMode": "plan", "toolPermission": "request-review", "enableTerminalSandbox": True,
        "permissions": {"allow": [], "ask": [],
                        "deny": ["command(*)", "unsandboxed(*)", "mcp(*)", "write_file(*)", "read_url(*)"]},
    }

    def command(self, executable, arguments, profile, schema):
        command = [executable, *arguments, "--input-format", "stream-json", "--output-format", "stream-json",
                   "--mode", "plan", "--sandbox", "--disable-slash-commands", "--settings",
                   json.dumps(self.settings), "--model", profile["model"], "--json-schema", str(schema),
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
        return AgentResult(result, structured(end.get("structured_output")) or structured(end.get("response")),
                           start.get("model"), end.get("usage", {}), end.get("conversation_id"), error)
