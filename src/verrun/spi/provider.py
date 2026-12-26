"""Provider preflight and the two distinct wire contracts used by the controller."""

from pathlib import Path
from threading import Event
from typing import Protocol, TypeVar, runtime_checkable


# Bind these to ProcessResult and AgentResult at the engine boundary. Extensions
# can describe the same contract without importing the controller or an adapter.
_Process = TypeVar("_Process", contravariant=True)
_Result = TypeVar("_Result", covariant=True)


@runtime_checkable
class ProviderTransportAdapter(Protocol):
    """Preflight shared by registered providers. The target is an executable or endpoint."""

    def sign_in(self, target: str, cwd: Path, /) -> tuple[str, str]: ...

    def check(self, target: str, cwd: Path, model: dict[str, str], /) -> str: ...


@runtime_checkable
class CliTransportAdapter(Protocol[_Process, _Result]):
    """A CLI adapter translates a command and a process result without starting a process."""

    def command(self, executable: str, arguments: list[str], profile: dict[str, str], schema: Path) -> list[str]: ...

    def prompt(self, text: str) -> str: ...

    def parse(self, result: _Process, requested_model: str) -> _Result: ...


@runtime_checkable
class HttpTransportAdapter(Protocol[_Result]):
    """The local adapter handles its own request and returns the decoded result."""

    def invoke(self, endpoint: str, model: str, prompt: str, cwd: Path, schema: Path,
               timeout: float, cancel: Event | None) -> _Result: ...


__all__ = ["CliTransportAdapter", "HttpTransportAdapter", "ProviderTransportAdapter"]
