"""Approved CLI interfaces and the values returned by every provider transport."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit


CATALOG = "model catalog available"
CLI_INTERFACES = {
    "codex": (["exec"], "read-only", "chatgpt"),
    "claude": (["-p"], "read-only", "claude.ai"),
    "gemini": ([], "isolated-plan", "google-subscription"),
}


CREDENTIAL_VALUE = re.compile(
    r"(?i)(?:\b(?:sk-|ghp_|AIza)[A-Za-z0-9_\-]{12,}\b|\beyJ[A-Za-z0-9_.\-]{22,}\b"
    r"|(?<=Bearer)(?P<bearer>[ \t]+)[A-Za-z0-9_.~+/\-]{20,}=*|(?<=://)[^/\s:@]+:[^/\s]+@)"
)


def redact(value):
    return CREDENTIAL_VALUE.sub(lambda m: (m.group("bearer") or "") + "[redacted]", value)


def requested_effort(profile, adapter):
    """Use the same value in the command and in the description shown to the owner."""
    return profile.get("effort") or getattr(adapter, "default_effort", None)


@dataclass
class ProcessResult:
    argv: list
    code: int
    duration: float
    stdout: str
    stderr: str


@dataclass
class AgentResult:
    process: ProcessResult
    data: dict | None
    model: str | None
    usage: dict
    session: str | None
    error: str | None = None


def valid_model(provider, model):
    """A CLI model is one identifier. Local catalogs can include a namespace and a tag."""
    if not isinstance(model, str):
        return False
    if provider == "local":
        return bool(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._/-]*(?::[A-Za-z0-9._-]+)?", model)
                    and len(model) <= 256 and ".." not in model and not CREDENTIAL_VALUE.search(model))
    return bool(re.fullmatch(r"[A-Za-z0-9._-]+", model))


def loopback(endpoint):
    """Return a numeric host and port, or None. No DNS, credentials, URL rewriting or caller-selected routes."""
    if not isinstance(endpoint, str):
        return None
    try:
        url = urlsplit(endpoint)
        port = url.port
    except ValueError:
        return None
    if not port or url.hostname not in {"127.0.0.1", "::1", "localhost"} or url.path not in {"", "/", "/v1", "/v1/"}:
        return None
    host = "[::1]" if url.hostname == "::1" else url.hostname
    if endpoint != f"http://{host}:{port}{url.path}":
        return None
    return ("::1" if url.hostname == "::1" else "127.0.0.1"), port


def valid_local(spec):
    return (isinstance(spec, dict) and set(spec) == {"endpoint", "permissions", "authentication", "default_model"}
            and spec["permissions"] == "read-only" and spec["authentication"] == "local-loopback"
            and loopback(spec["endpoint"]) is not None and valid_model("local", spec["default_model"]))
