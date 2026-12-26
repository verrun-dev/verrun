"""Stateless OpenAI-compatible local calls with bounded, read-only snapshot access."""
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
import stat
from threading import Event, Thread
import time

from . import ProcessFailure
from ..kernel import Blocked, require, safe_path
from ..provider_contract import AgentResult, CATALOG, ProcessResult, loopback, redact, valid_model


MAX_BYTES = 2 * 1024 * 1024
MAX_TOOLS = 8
READ_LIMIT = 64 * 1024
SCAN_LIMIT = 4 * 1024 * 1024


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate field in local model JSON")
    return result


def decode(data):
    try:
        return json.loads(data, object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError):
        raise Blocked("Invalid JSON from local model server") from None


def check_time(cancel, deadline):
    if cancel is not None and cancel.is_set():
        raise ProcessFailure("cancelled", "local")
    if time.monotonic() >= deadline:
        raise ProcessFailure("timeout", "local")


def interrupt(sock, cancel, deadline, finished):
    """A peer sending bytes slowly can outlive the per-read timeout. Wake the reader on cancellation too."""
    while not finished.wait(0.2):
        if time.monotonic() >= deadline or (cancel is not None and cancel.is_set()):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return


def request(endpoint, route, data, timeout, cancel=None):
    """Fixed HTTP routes and a numeric loopback address. Never follow redirects or use proxies or auth."""
    address = loopback(endpoint)
    require(address and route == ("/v1/models" if data is None else "/v1/chat/completions"),
            "Invalid local loopback endpoint or route")
    deadline = time.monotonic() + timeout
    finished = Event()
    connection = HTTPConnection(*address, timeout=timeout)
    try:
        body = json.dumps(data).encode() if data is not None else None
        require(body is None or len(body) <= MAX_BYTES, "Local request exceeds the byte limit")
        check_time(cancel, deadline)
        connection.connect()
        Thread(target=interrupt, args=(connection.sock, cancel, deadline, finished), daemon=True).start()
        check_time(cancel, deadline)
        connection.request("GET" if body is None else "POST", route, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        require(response.status == 200, f"Local model server returned HTTP {response.status}")
        raw = response.read(MAX_BYTES + 1)
        check_time(cancel, deadline)
        require(len(raw) <= MAX_BYTES, "Local model response exceeds the byte limit")
        return decode(raw)
    except TimeoutError:
        raise ProcessFailure("timeout", "local") from None
    except (OSError, HTTPException):
        check_time(cancel, deadline)
        raise Blocked("Local model server is unavailable") from None
    finally:
        finished.set()
        connection.close()


def matches(value, schema):
    """Check the JSON Schema subset used by Verrun before handing the result to the stage validator."""
    if "anyOf" in schema and not any(matches(value, option) for option in schema["anyOf"]):
        return False
    if "type" not in schema:
        return "anyOf" in schema
    kind = {dict: "object", list: "array", str: "string", bool: "boolean", type(None): "null"}.get(type(value))
    expected = schema["type"]
    if kind not in (expected if isinstance(expected, list) else [expected]):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if kind == "object":
        fields = schema["properties"]
        return (value.keys() >= set(schema["required"]) and value.keys() <= fields.keys()
                and all(matches(item, fields[key]) for key, item in value.items()))
    if kind == "array":
        return (schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value))
                and all(matches(v, schema["items"]) for v in value))
    if kind == "string":
        return len(value) >= schema.get("minLength", 0)
    return True


TOOLS = {
    "list_files": ("List paths under a directory in the snapshot", "path", False),
    "read_file": ("Read a UTF-8 file in the snapshot", "path", True),
    "search_text": ("Find a literal text in snapshot files", "text", True),
}


def tools():
    return [{"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "additionalProperties": False, "properties": {key: {"type": "string"}},
        "required": [key] if required else []}}} for name, (description, key, required) in TOOLS.items()]


def checked(root, name):
    require(isinstance(name, str) and len(name) <= 1024 and name not in ("", ".") and "\0" not in name
            and not root.is_symlink() and all(part.casefold() not in {".verrun", ".git"}
                                            and not part.casefold().startswith(".env") for part in Path(name).parts),
            "Invalid local tool path")
    return safe_path(root, name)


def regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def read_snapshot(root, relative):
    """Refuse links and special files even if a component changes between inspection and opening."""
    parts = checked(root, relative).relative_to(root).parts
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    folder = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
        require(regular(os.stat(parts[-1], dir_fd=folder, follow_symlinks=False)), "Expected a private snapshot file")
        with os.fdopen(os.open(parts[-1], flags, dir_fd=folder), "rb") as source:
            require(regular(os.fstat(source.fileno())), "Local tool may only read private snapshot files")
            return source.read(READ_LIMIT)
    finally:
        os.close(folder)


def files(root, directory):
    count = 0
    for current, dirs, names in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in {".git", ".verrun"} and not d.startswith(".env"))
        for name in sorted(names):
            if name.startswith(".env"):
                continue
            relative = (Path(current) / name).relative_to(root).as_posix()
            path = checked(root, relative)
            if regular(path.lstat()):
                yield relative
                count += 1
                if count >= 2048:
                    return


def tool(root, name, args):
    require(isinstance(name, str) and name in TOOLS and isinstance(args, dict), "Unsupported local tool")
    _, key, required = TOOLS[name]
    value = args.get(key, "")
    require(args.keys() <= {key} and isinstance(value, str) and len(value) <= 1024 and (not required or value),
            "Invalid local tool arguments")
    if name == "read_file":
        return read_snapshot(root, value).decode(errors="replace")
    directory = checked(root, value) if name == "list_files" and value not in ("", ".") else root
    require(directory.is_dir(), "Local listing requires a snapshot directory")
    lines, scanned, size = [], 0, 0
    for relative in files(root, directory):
        if name == "list_files":
            lines.append(relative)
            size += len(relative) + 1
        else:
            raw = read_snapshot(root, relative)
            scanned += len(raw)
            for number, line in enumerate(raw.decode(errors="replace").splitlines(), 1):
                if value in line:
                    lines.append(f"{relative}:{number}: {line[:400]}")
                    size += len(lines[-1]) + 1
                    if size >= READ_LIMIT:
                        break
        if size >= READ_LIMIT or scanned >= SCAN_LIMIT:
            break
    return "\n".join(lines)[:READ_LIMIT]


class LocalHttpProvider:
    default_effort = login = None

    def __init__(self, transport=None):
        self.transport = transport

    def send(self, endpoint, data, timeout, cancel=None):
        require(loopback(endpoint), "Local model requires a loopback endpoint")
        route = "/v1/models" if data is None else "/v1/chat/completions"
        result = (self.transport(endpoint, route, data, timeout) if self.transport
                  else request(endpoint, route, data, timeout, cancel))
        require(isinstance(result, dict), "Local server must return a JSON object")
        return result

    def catalog(self, endpoint, cwd):
        items = self.send(endpoint, None, 5).get("data")
        require(isinstance(items, list), "No local model catalog")
        names = {entry["id"] for entry in items if isinstance(entry, dict) and valid_model("local", entry.get("id"))}
        require(names, "No local models listed")
        return names

    def sign_in(self, endpoint, cwd):
        self.catalog(endpoint, cwd)
        return CATALOG, "local loopback"

    def check(self, endpoint, cwd, model):
        require(model["model"] in self.catalog(endpoint, cwd), "Requested model missing from the local catalog")
        return "Local loopback model available"

    def invoke(self, endpoint, model, prompt, cwd, schema, timeout, cancel):
        started = time.monotonic()
        definition = json.loads(schema.read_text())
        messages = [{"role": "user", "content": redact(prompt)}]
        usage = {"input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "requests": 0}
        deadline = started + timeout
        while True:
            data = {"model": model, "messages": messages.copy(), "stream": False, "response_format": {
                "type": "json_schema", "json_schema": {"name": "verrun", "strict": True, "schema": definition}}}
            if usage["tool_calls"] < MAX_TOOLS:
                data["tools"] = tools()
            check_time(cancel, deadline)
            response = self.send(endpoint, data, deadline - time.monotonic(), cancel)
            check_time(cancel, deadline)
            usage["requests"] += 1
            require(response.get("model") == model, "Local server returned a different model")
            choices = response.get("choices")
            require(isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict),
                    "Expected one choice from the local server")
            message = choices[0].get("message")
            require(isinstance(message, dict) and message.get("role") == "assistant", "Invalid local assistant message")
            counts = response.get("usage")
            for key, target in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
                if target in usage and isinstance(counts, dict) and type(counts.get(key)) is int and counts[key] >= 0:
                    usage[target] += counts[key]
                else:
                    usage.pop(target, None)  # A partial total would understate actual usage.
            calls = message.get("tool_calls")
            if calls is None or calls == []:
                require(choices[0].get("finish_reason") == "stop", "Local model did not finish")
                answer = decode(message.get("content"))
                require(matches(answer, definition), "Local model response violates the required JSON schema")
                result = ProcessResult(["local", "/v1/chat/completions"], 0, round(time.monotonic() - started, 3),
                                       json.dumps(answer), "")
                return AgentResult(result, answer, model, usage, None)
            require(isinstance(calls, list) and len(calls) + usage["tool_calls"] <= MAX_TOOLS,
                    "Local model exceeded its read-only tool limit")
            messages.append({"role": "assistant", "content": None, "tool_calls": calls})
            for item in calls:
                require(isinstance(item, dict) and item.get("type") == "function" and isinstance(item.get("id"), str)
                        and isinstance(item.get("function"), dict), "Invalid local tool call")
                check_time(cancel, deadline)
                action = item["function"]
                try:
                    content = tool(cwd, action.get("name"), decode(action.get("arguments")))
                except (OSError, UnicodeError):
                    raise Blocked("Local tool could not read the snapshot") from None
                messages.append({"role": "tool", "tool_call_id": item["id"], "content": redact(content)})
                usage["tool_calls"] += 1
