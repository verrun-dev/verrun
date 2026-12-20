"""Immutable evidence values shared by test report readers."""

from dataclasses import dataclass
from typing import Protocol
from xml.etree import ElementTree as ET


class InvalidEvidence(ValueError):
    """A report contradicts itself or cannot establish test outcomes."""


@dataclass(frozen=True, slots=True)
class CaseId:
    module: str
    suite: str
    classname: str
    name: str
    origin: str | None = None


@dataclass(frozen=True, slots=True)
class TestCase:
    identity: CaseId
    status: str
    failure_type: str = ""
    message: str = ""
    # Some streams give a source location only on failure. Keep this separate
    # from CaseId so the same test can be matched when it later passes.
    failure_origin: str | None = None


@dataclass(frozen=True, slots=True)
class Counts:
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0

    def __add__(self, other: "Counts") -> "Counts":
        return Counts(self.tests + other.tests, self.failures + other.failures,
                      self.errors + other.errors, self.skipped + other.skipped)


@dataclass(frozen=True, slots=True)
class SuiteEvidence:
    name: str
    counts: Counts
    cases: tuple[TestCase, ...]


@dataclass(frozen=True, slots=True)
class ReportEvidence:
    original_sha256: str
    suites: tuple[SuiteEvidence, ...]

    @property
    def counts(self) -> Counts:
        return sum((suite.counts for suite in self.suites), Counts())


class EvidenceParser(Protocol):
    def parse(self, data: bytes, *, module: str = "") -> ReportEvidence:
        """Read one already captured report, or raise InvalidEvidence."""
        ...


class NoDoctype(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise InvalidEvidence("DOCTYPE is not permitted in test evidence")


def counted_suite(name, cases):
    """Only observed outcomes are counted. Producer counters are checked separately."""
    cases = tuple(cases)
    counts = Counts(len(cases), *(sum(c.status == k for c in cases) for k in ("failure", "error", "skipped")))
    return SuiteEvidence(name, counts, cases)


from .junit import DEFAULT_FORMAT, JUnitParser as XmlReader

REPORT_SUFFIXES = {DEFAULT_FORMAT: (".xml",), "go_json": (".json", ".jsonl", ".ndjson"), "trx": (".trx",)}


def parser_for(report_format=DEFAULT_FORMAT, *, source_prefix="", failure_text="attribute", report_identity="default") -> EvidenceParser:
    """Select the approved reader, never guess from the file contents."""
    from .go_json import GoTestJsonParser
    from .trx import TrxParser
    if report_format == "go_json":
        return GoTestJsonParser(source_prefix)
    if report_format == "trx":
        return TrxParser()
    if report_format != DEFAULT_FORMAT:
        raise InvalidEvidence("Unsupported report format")
    return XmlReader(failure_text, report_identity)
