"""Shared evidence values and on-demand selection of approved readers."""

from .types import (DEFAULT_FORMAT, CaseId, Counts, EvidenceParser, InvalidEvidence, NoDoctype,
                    ReportEvidence, SuiteEvidence, TestCase, counted_suite)


REPORT_SUFFIXES = {DEFAULT_FORMAT: (".xml",), "go_json": (".json", ".jsonl", ".ndjson"), "trx": (".trx",)}
__all__ = ["DEFAULT_FORMAT", "REPORT_SUFFIXES", "CaseId", "Counts", "EvidenceParser", "InvalidEvidence",
           "NoDoctype", "ReportEvidence", "SuiteEvidence", "TestCase", "XmlReader", "counted_suite", "parser_for"]


def _xml_reader():
    from .junit import JUnitParser as XmlReader
    return XmlReader


def __getattr__(name):
    """Keep the original reader alias without loading a reader when importing evidence types."""
    if name == "XmlReader":
        return _xml_reader()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def parser_for(report_format=DEFAULT_FORMAT, *, source_prefix="", failure_text="attribute",
               report_identity="default") -> EvidenceParser:
    """Select the approved reader, never guess from the file contents."""
    if report_format == "go_json":
        from .go_json import GoTestJsonParser
        return GoTestJsonParser(source_prefix)
    if report_format == "trx":
        from .trx import TrxParser
        return TrxParser()
    if report_format != DEFAULT_FORMAT:
        raise InvalidEvidence("Unsupported report format")
    reader = _xml_reader()
    return reader(failure_text, report_identity)
