"""Contract for provider transport adapters (CLI and local HTTP)."""
from pathlib import Path
from typing import Any, Protocol


class ProviderTransportAdapter(Protocol):
    def command(self, model: dict[str, Any], prompt: str, cwd: Path, schema_path: Path | None) -> list[str]:
        """Build the provider invocation command."""
        ...

    def parse(self, raw: str, *, schema: dict[str, Any] | None = None) -> dict[str, Any]:
        """Parse provider output into a structured result payload."""
        ...

    def prompt(self, text: str) -> str:
        """Format prompt text for this transport."""
        ...

    def check(self, model: dict[str, Any], cwd: Path) -> Any:
        """Verify local availability and authentication without modifying project state."""
        ...


__all__ = ["ProviderTransportAdapter"]
