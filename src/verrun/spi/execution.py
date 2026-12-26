"""Operations shared by the local and isolated build backends."""
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ExecutionBackend(Protocol):
    mode: str
    isolated: bool

    def scratch(self, prefix: str) -> AbstractContextManager[Path]: ...

    def runtime_identity(self, quality: Any, cwd: Path) -> list[dict[str, Any]]: ...

    def run(self, argv: list[str], cwd: Path, *, runner: Callable[..., Any], **options: Any) -> Any: ...


__all__ = ["ExecutionBackend"]
