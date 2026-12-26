"""Contract for build execution backends (local or OS-isolated)."""
from pathlib import Path
from typing import Any, Protocol


class ExecutionBackend(Protocol):
    def available(self) -> bool:
        """Return True when this backend can run commands safely on the current host."""
        ...

    def run(self, argv: list[str], cwd: Path, *, runner: Any, **options: Any) -> Any:
        """Execute a permitted build or test command and return its captured result."""
        ...


__all__ = ["ExecutionBackend"]
