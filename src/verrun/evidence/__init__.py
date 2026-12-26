"""Immutable evidence values shared by test report readers."""


from .types import (CaseId, Counts, EvidenceParser, InvalidEvidence, NoDoctype, ReportEvidence,
                    SuiteEvidence, TestCase, counted_suite)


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
