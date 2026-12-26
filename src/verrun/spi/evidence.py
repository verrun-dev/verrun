"""Evidence parser contracts re-exported for extensions and internal adapters."""
from dataclasses import dataclass

from ..evidence.types import (CaseId, Counts, EvidenceParser, InvalidEvidence, ReportEvidence, SuiteEvidence,
                              TestCase)


@dataclass(frozen=True, slots=True)
class EvidenceFormatSpec:
    """Metadata describing a guarded test-report reader."""

    format_id: str
    suffixes: tuple[str, ...]
    guarded: bool = True


__all__ = [
    "CaseId",
    "Counts",
    "EvidenceFormatSpec",
    "EvidenceParser",
    "InvalidEvidence",
    "ReportEvidence",
    "SuiteEvidence",
    "TestCase",
]
