"""Strict reader for flat JUnit XML reports; never opens a report path."""

import hashlib
import re
from xml.etree import ElementTree as ET

from . import CaseId, Counts, InvalidEvidence, ReportEvidence, SuiteEvidence, TestCase


COUNTERS = ("tests", "failures", "errors", "skipped")
STATUSES = {"failure", "error", "skipped"}
MESSAGE_MAX = 4000
PATH_LIKE = re.compile(r"[A-Za-z0-9._@+-]+(?:/[A-Za-z0-9._@+-]+)*\.[A-Za-z0-9]+")


def check_counters(element, actual, *, required=()):
    for key in COUNTERS:
        value = element.get(key)
        if value is None:
            if key in required:
                raise InvalidEvidence(f"Missing {key} counter")
            continue
        if not re.fullmatch(r"[0-9]+", value):
            raise InvalidEvidence(f"Invalid {key} counter")
        try:
            declared = int(value)
        except ValueError as error:
            raise InvalidEvidence(f"Invalid {key} counter") from error
        if declared != getattr(actual, key):
            raise InvalidEvidence(f"{key} counter differs from testcase outcomes")
    # Some producers also count disabled tests; a nonzero value cannot hide
    # behind a suite that reports no corresponding skipped testcase.
    disabled = element.get("disabled")
    if disabled is not None:
        if not re.fullmatch(r"[0-9]+", disabled):
            raise InvalidEvidence("Invalid disabled counter")
        try:
            count = int(disabled)
        except ValueError as error:
            raise InvalidEvidence("Invalid disabled counter") from error
        if count > actual.skipped:
            raise InvalidEvidence("Disabled tests lack skipped testcase outcomes")


def outcome_message(status, failure_text):
    """The message of a failure or error. Some producers, such as vitest and jest, write it in the element's text
    instead of its message attribute: with attribute_or_body that text is read too."""
    attribute = status.get("message", "")
    if failure_text != "attribute_or_body":
        return attribute
    body = " ".join((status.text or "").split())
    if not body or body == attribute:
        return attribute
    return (f"{attribute} {body}" if attribute else body)[:MESSAGE_MAX]


def case_origin(case, suite, report_identity):
    """origin as file::name. unittest writes it; with classname_path it comes from the file or classname attribute
    of a producer that names the test file there, such as src/cart.test.ts."""
    if case.get("origin") or report_identity != "classname_path":
        return case.get("origin")
    for value in (case.get("file"), case.get("classname"), suite.get("file")):
        if isinstance(value, str) and PATH_LIKE.fullmatch(value.removeprefix("./")):
            return f"{value.removeprefix('./')}::{case.get('name') or ''}"
    return None


def read_case(case, suite, module, failure_text="attribute", report_identity="default", element=None):
    statuses = [node for node in case if node.tag in STATUSES]
    if len(statuses) > 1:
        raise InvalidEvidence("Multiple outcomes for one testcase")
    if any(node.tag in {"testsuite", "testsuites", "testcase"} for node in case.iter() if node is not case):
        raise InvalidEvidence("Unexpected nested testcase or suite")
    if len([node for node in case.iter() if node.tag in STATUSES]) != len(statuses):
        raise InvalidEvidence("Nested testcase outcome")
    status = statuses[0] if statuses else None
    # Do not silently treat a non-running or contradictory testcase status as passed.
    declared = case.get("status", "run").lower()
    known = {"passed": "passed", "success": "passed", "failure": "failure", "failed": "failure",
             "error": "error", "skipped": "skipped", "notrun": "skipped", "disabled": "skipped"}
    if declared != "run" and known.get(declared) != (status.tag if status is not None else "passed"):
        raise InvalidEvidence("Unsupported or contradictory testcase status attribute")
    name = case.get("name") or (case.get("classname") or suite if status is not None and status.tag == "error" else "")
    if not name:
        raise InvalidEvidence("Missing testcase name")
    identity = CaseId(module, suite, case.get("classname") or suite, name,
                      case_origin(case, element if element is not None else {}, report_identity))
    return TestCase(identity, status.tag if status is not None else "passed",
                    status.get("type", "") if status is not None else "",
                    outcome_message(status, failure_text) if status is not None else "")


def read_suite(element, module, failure_text="attribute", report_identity="default"):
    name = element.get("name")
    if not name:
        raise InvalidEvidence("Missing testsuite name")
    cases = tuple(read_case(case, name, module, failure_text, report_identity, element)
                  for case in element.findall("testcase"))
    if len(list(element.iter("testcase"))) != len(cases):
        raise InvalidEvidence("Unexpected nested testcase")
    if any(node.tag in {"testsuite", "testsuites"} for node in element.iter() if node is not element):
        raise InvalidEvidence("Unexpected nested testsuite")
    # Outcomes must belong to a direct testcase, never directly to a suite or a properties block.
    expected = sum(case.status in STATUSES for case in cases)
    if sum(node.tag in STATUSES for node in element.iter()) != expected:
        raise InvalidEvidence("Unowned testcase outcome")
    counts = Counts(len(cases), sum(case.status == "failure" for case in cases),
                    sum(case.status == "error" for case in cases), sum(case.status == "skipped" for case in cases))
    check_counters(element, counts, required=("tests", "failures", "errors"))
    return SuiteEvidence(name, counts, cases)


class NoDoctype(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise InvalidEvidence("DOCTYPE is not permitted in test evidence")


class JUnitParser:
    def __init__(self, failure_text="attribute", report_identity="default"):
        self.failure_text = failure_text
        self.report_identity = report_identity

    def parse(self, data: bytes, *, module: str = "") -> ReportEvidence:
        try:
            root = ET.fromstring(data, parser=ET.XMLParser(target=NoDoctype()))
        except ET.ParseError as error:
            raise InvalidEvidence("Malformed XML") from error
        if root.tag == "testsuite":
            suites = (read_suite(root, module, self.failure_text, self.report_identity),)
        elif root.tag == "testsuites":
            children = root.findall("testsuite")
            if len(list(root.iter("testsuite"))) != len(children):
                raise InvalidEvidence("Expected direct testsuites")
            suites = tuple(read_suite(child, module, self.failure_text, self.report_identity) for child in children)
            if len(list(root.iter("testcase"))) != sum(suite.counts.tests for suite in suites):
                raise InvalidEvidence("Unowned testcase")
            if sum(node.tag in STATUSES for node in root.iter()) != sum(
                    suite.counts.failures + suite.counts.errors + suite.counts.skipped for suite in suites):
                raise InvalidEvidence("Unowned testcase outcome")
        else:
            raise InvalidEvidence("Unexpected XML root")
        report = ReportEvidence(hashlib.sha256(data).hexdigest(), suites)
        if root.tag == "testsuites":
            check_counters(root, report.counts, required=COUNTERS if not suites else ())
        return report
