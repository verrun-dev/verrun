"""Layer 1 Service Provider Interfaces (SPI) for Verrun extensions and adapters."""
from .evidence import (CaseId, Counts, EvidenceFormatSpec, EvidenceParser, InvalidEvidence, ReportEvidence,
                       SuiteEvidence, TestCase)
from .execution import ExecutionBackend
from .provider import CliTransportAdapter, HttpTransportAdapter, ProviderTransportAdapter
from .technology import StarterProvider, TechnologyModuleSpec, TechnologyRecogniser

__all__ = [
    "CaseId",
    "CliTransportAdapter",
    "Counts",
    "EvidenceFormatSpec",
    "EvidenceParser",
    "ExecutionBackend",
    "HttpTransportAdapter",
    "InvalidEvidence",
    "ProviderTransportAdapter",
    "ReportEvidence",
    "StarterProvider",
    "SuiteEvidence",
    "TechnologyModuleSpec",
    "TechnologyRecogniser",
    "TestCase",
]
