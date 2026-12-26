"""Official CLI argument, prompt, stream and response formats."""
import json

from pathlib import Path
import re
import tomllib

from ..kernel import Blocked, VerrunError, require

FORMAT_FILE = Path(__file__).resolve().parents[1] / "defaults/provider-flags.toml"


def format_flags(provider):
    """Read only format switches, with one fixed purpose and arity each, from the installed engine."""
    allowed = {"schema": r"--(?:(?:output|json)-)?schema",
               "output": r"--(?:stream-)?json" if provider == "codex" else r"--(?:output|response)-format"}
    if provider == "gemini":
        allowed["input"] = r"--(?:input|request)-format"
    try:
        with FORMAT_FILE.open("rb") as stream:
            flags = tomllib.load(stream)[provider]
    except (OSError, ValueError, KeyError) as error:
        raise Blocked(f"Cannot read installed format flags for {provider}") from error
    require(isinstance(flags, dict) and flags.keys() == allowed.keys() and all(
        isinstance(flag, str) and re.fullmatch(allowed[key], flag) for key, flag in flags.items()),
        f"Unsupported format flag for {provider}")
    return flags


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


class ProcessFailure(VerrunError):
    def __init__(self, kind, label, result=None):
        super().__init__(f"{label}: {kind}")
        self.kind = kind
        self.result = result
