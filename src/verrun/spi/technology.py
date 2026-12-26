"""Contracts for built-in and external data-only technology proposal plugins."""
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class TechnologyRecogniser(Protocol):
    def __call__(
        self,
        root: Path,
        names: Sequence[str],
        read: Callable[[str], str | None],
        project: str,
        tracked: Sequence[str] | None,
    ) -> dict[str, Any] | str | None:
        """Inspect repository files and return a proposal dict, a reason string, or None."""
        ...


class StarterProvider(Protocol):
    def __call__(self, project: str, about: str, *extra: Any) -> tuple[Any, dict[str, str]]:
        """Return starter metadata and generated file contents for a new repository."""
        ...


@dataclass(frozen=True, slots=True)
class TechnologyModuleSpec:
    """Metadata describing a discovered technology plugin."""

    name: str
    order: int
    has_starter: bool = False
    external: bool = False


__all__ = ["StarterProvider", "TechnologyModuleSpec", "TechnologyRecogniser"]
