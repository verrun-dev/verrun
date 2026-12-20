"""Approved CLI interfaces and the values returned by every provider transport."""
from dataclasses import dataclass


CLI_INTERFACES = {
    "codex": (["exec"], "read-only", "chatgpt"),
    "claude": (["-p"], "read-only", "claude.ai"),
    "gemini": ([], "isolated-plan", "google-subscription"),
}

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
