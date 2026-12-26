"""Contracts for built-in and external data-only technology proposal plugins."""
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeAlias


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


# The dispatcher chooses one exact arity from STARTER_SUBJECT and STARTER_QUESTIONS.
_StarterFiles = tuple[tuple[str, ...], dict[str, str]]
StarterProvider: TypeAlias = (
    Callable[[str, str], _StarterFiles]
    | Callable[[str, str, str], _StarterFiles]
    | Callable[[str, str, str, tuple[str, ...]], _StarterFiles]
)


@dataclass(frozen=True, slots=True)
class TechnologyModuleSpec:
    """Metadata describing a discovered technology plugin."""

    name: str
    order: int
    has_starter: bool = False
    external: bool = False


__all__ = ["StarterProvider", "TechnologyModuleSpec", "TechnologyRecogniser"]
