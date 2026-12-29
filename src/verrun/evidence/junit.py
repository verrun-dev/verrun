"""Strict reader for JUnit XML reports; never opens a report path."""

import hashlib
import json
import re
from xml.etree import ElementTree as ET

from .types import DEFAULT_FORMAT, CaseId, Counts, InvalidEvidence, NoDoctype, ReportEvidence, TestCase, counted_suite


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
    if report_identity == "binary_name":
        # An integration-test binary is named after its direct tests/*.rs file.
        owner = case.get("classname")
        if (not owner or owner != suite.get("name") or case.get("origin")
                or owner.endswith(".rs") or owner.count("::") > 1):
            raise InvalidEvidence("Ambiguous test binary")
        if match := re.fullmatch(r"[\w-]+::([\w-]+)", owner):
            return f"tests/{match[1]}.rs::{case.get('name') or ''}"
        return None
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
    origin = case_origin(case, element if element is not None else {}, report_identity)
    if origin and suite.startswith("@["):
        # Saved RED identity otherwise prefers origin and would lose the ancestors.
        filename, separator, method = origin.partition("::")
        if not (filename and separator and method):
            raise InvalidEvidence("Invalid nested testcase origin")
        origin = filename + "::" + json.dumps([suite, method], ensure_ascii=False)
    identity = CaseId(module, suite, case.get("classname") or suite, name, origin)
    return TestCase(identity, status.tag if status is not None else "passed",
                    status.get("type", "") if status is not None else "",
                    outcome_message(status, failure_text) if status is not None else "")


def read_suites(element, module, failure_text, report_identity, parents=()):
    part = element.get("name")
    if not part:
        raise InvalidEvidence("Missing testsuite name")
    if len(parents) >= 64:
        raise InvalidEvidence("Too many testsuite levels")
    path = (*parents, part)
    # Encode the sequence, never join on a separator that could appear in a name.
    name = "@" + json.dumps(path, ensure_ascii=False) if parents or part.startswith("@[") else part
    cases = tuple(read_case(case, name, module, failure_text, report_identity, element)
                  for case in element.findall("testcase"))
    direct = counted_suite(name, cases)
    children = element.findall("testsuite")
    suites = [direct] if cases or not children else []
    total = direct.counts
    for child in children:
        nested, aggregate = read_suites(child, module, failure_text, report_identity, path)
        suites.extend(nested)
        total += aggregate
    check_counters(element, total, required=("tests", "failures", "errors"))
    return suites, total


def validate_structure(node):
    # Metadata cannot own tests or outcomes. Reject unknown namespaces on evidence
    # elements and retry statuses, which cannot certify a single clean test run.
    allowed = {"testsuites": {"testsuite"}, "testsuite": {"testsuite", "testcase"}, "testcase": STATUSES}
    structural = set(allowed) | STATUSES | {"flakyFailure", "flakyError", "rerunFailure", "rerunError"}
    for parent in node.iter():
        for child in parent:
            if child.tag.split("}")[-1] in structural and child.tag not in allowed.get(parent.tag, ()):
                raise InvalidEvidence("Unexpected or unowned testcase, suite or outcome")


class JUnitParser:
    def __init__(self, failure_text="attribute", report_identity="default"):
        self.failure_text = failure_text
        self.report_identity = report_identity

    def parse(self, data: bytes, *, module: str = "") -> ReportEvidence:
        try:
            root = ET.fromstring(data, parser=ET.XMLParser(target=NoDoctype()))
        except (ET.ParseError, ValueError, LookupError) as error:
            raise InvalidEvidence("Malformed XML") from error
        validate_structure(root)
        if root.tag not in {"testsuite", "testsuites"}:
            raise InvalidEvidence("Unexpected XML root")
        suites = []
        for element in ([root] if root.tag == "testsuite" else root.findall("testsuite")):
            children, _ = read_suites(element, module, self.failure_text, self.report_identity)
            suites.extend(children)
        if self.report_identity == "binary_name":
            # One report is for one package. Two crates can otherwise claim the same tests/name.rs.
            packages = {c.identity.classname.partition("::")[0] for s in suites for c in s.cases if c.identity.origin}
            if len(packages) > 1:
                raise InvalidEvidence("Ambiguous test binary")
        report = ReportEvidence(hashlib.sha256(data).hexdigest(), tuple(suites))
        if root.tag == "testsuites":
            check_counters(root, report.counts, required=COUNTERS if not suites else ())
        return report
