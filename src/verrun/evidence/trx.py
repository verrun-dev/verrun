"""Read native Visual Studio test results. Never follow references in a report."""
import hashlib
import re
from xml.etree import ElementTree as ET

from .types import CaseId, InvalidEvidence, NoDoctype, ReportEvidence, TestCase, counted_suite


NAMESPACE = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"
OUTCOMES = {"Passed": "passed", "Failed": "failure", "NotExecuted": "skipped", "Error": "error"}


def one(parent, tag):
    children = parent.findall(tag)
    if len(children) != 1:
        raise InvalidEvidence(f"Expected a single {tag}")
    return children[0]


def verify_summary(root, counts):
    summary = one(root, "ResultSummary")
    if summary.get("outcome") not in (("Failed", "Error") if counts.failures or counts.errors else ("Completed", "Passed")):
        raise InvalidEvidence("Contradictory run outcome")
    counters = one(summary, "Counters").attrib
    expected = {"total": counts.tests, "executed": counts.tests - counts.skipped,
                "passed": counts.tests - counts.failures - counts.skipped - counts.errors,
                "failed": counts.failures, "error": counts.errors, "notExecuted": counts.skipped}
    if not {"total", "executed", "passed", "failed"} <= counters.keys():
        raise InvalidEvidence("Missing run counters")
    for name, value in counters.items():
        # VSTest writes 0 for notExecuted even for skips. Total - executed
        # must still match the exact number of NotExecuted results.
        if name == "notExecuted" and value == "0":
            continue
        if not re.fullmatch(r"[0-9]{1,18}", value) or int(value) != expected.get(name, 0):
            raise InvalidEvidence(f"Contradictory {name} counter")


class TrxParser:
    def parse(self, data: bytes, *, module: str = "") -> ReportEvidence:
        try:
            root = ET.fromstring(data, parser=ET.XMLParser(target=NoDoctype()))
        except (ET.ParseError, ValueError, LookupError) as error:
            raise InvalidEvidence("Malformed TRX report") from error
        namespace = NAMESPACE if root.tag.startswith(NAMESPACE) else ""
        for node in root.iter():
            if not node.tag.startswith(namespace) or "}" in node.tag.removeprefix(namespace):
                raise InvalidEvidence("Unsupported TRX namespace")
            node.tag = node.tag.removeprefix(namespace)
        if root.tag != "TestRun":
            raise InvalidEvidence("Expected TestRun")
        results = one(root, "Results")
        if (len(list(root.iter("UnitTestResult"))) != len(results) or len(list(root.iter("Counters"))) != 1
                or len(list(root.iter("ResultSummary"))) != 1):
            raise InvalidEvidence("Unexpected nested result or summary")
        definitions = {}
        if root.find("TestDefinitions") is not None:
            for unit in one(root, "TestDefinitions"):
                key = unit.get("id")
                if unit.tag != "UnitTest" or not key or key in definitions:
                    raise InvalidEvidence("Missing or duplicate test definition")
                method = one(unit, "TestMethod")
                if not (method.get("className") and method.get("name")):
                    raise InvalidEvidence("Incomplete test method definition")
                definitions[key] = method.get("className"), method.get("name")
        grouped, seen = {}, set()
        for result in results:
            name, key, outcome = result.get("testName"), result.get("testId"), result.get("outcome")
            if result.tag != "UnitTestResult" or not name or outcome not in OUTCOMES:
                raise InvalidEvidence("Unsupported test result")
            if definitions:
                if key not in definitions:
                    raise InvalidEvidence("Unknown test definition")
                owner, method = definitions[key]
                display = name.removeprefix(owner + ".")
                if display != method and not display.startswith((method + "(", method + "[")):
                    raise InvalidEvidence("Contradictory test identity")
            else:
                owner, _, display = name.rpartition(".")
                owner = owner or "TestRun"
            identity = CaseId(module, owner, owner, display)
            if identity in seen or not display:
                raise InvalidEvidence("Missing or duplicate test identity")
            seen.add(identity)
            message = result.findtext("Output/ErrorInfo/Message") or ""
            if outcome == "Passed" and result.find("Output/ErrorInfo") is not None:
                raise InvalidEvidence("Passed test has error information")
            case = TestCase(identity, OUTCOMES[outcome], outcome if outcome in {"Failed", "Error"} else "", message[:4000])
            grouped.setdefault(owner, []).append(case)
        suites = tuple(counted_suite(owner, cases) for owner, cases in grouped.items())
        report = ReportEvidence(hashlib.sha256(data).hexdigest(), suites)
        verify_summary(root, report.counts)
        return report


_NON_CODE = re.compile(r'//[^\n]*|/\*.*?\*/|""".*?"""|@"(?:[^"]|"")*"|"(?:\\.|[^"\\])*"|'
                       r"'(?:\\.|[^'\\])'", re.S)
_SPACE = re.compile(r"\bnamespace\s+(\w+(?:\s*\.\s*\w+)*)\s*$")
_TYPE = re.compile(r"\b(?:class|record(?!\s+struct\b)(?:\s+class)?)\s+(\w+)\b")
_TEST = re.compile(r"\[\s*(?:global::)?(?:\w+\.)*(?:Fact|Theory|Test|TestCase|TestCaseSource|"
                   r"TestMethod|DataTestMethod)(?:Attribute)?\s*[(,\]]")
_METHOD = re.compile(r"\]\s*(?:[\w.<>?,]+\s+)+@?\w+\s*\(")


def new_test_owners(text):
    """Direct conventional test methods in concrete, top-level C# classes and records.

    TRX names the class, not the source file. Do not infer ownership from a helper,
    inherited or partial declaration, or conditional compilation.
    """
    code = _NON_CODE.sub(" ", text)
    if re.search(r"(?m)^\s*#\s*if\b", code):
        return set()
    owners, start = set(), 0
    scopes = [("", None)]  # Namespace prefix or None inside a type, direct test owner.
    for token in re.finditer(r"[{};]", code):
        header = code[start:token.start()].strip()
        start = token.end()
        if token[0] == "}":
            if len(scopes) == 1:
                return set()
            scopes.pop()
            continue
        prefix, owner = scopes[-1]
        child = (None, None)
        if prefix is not None and (space := _SPACE.search(header)):
            child = (prefix + re.sub(r"\s", "", space[1]) + ".", None)
            if token[0] == ";":
                scopes[-1] = child
        elif prefix is not None and (decl := _TYPE.search(header)):
            if not (re.search(r"\b(abstract|partial|file)\b", header[:decl.start()])
                    or header[decl.end():].lstrip().startswith("<")):
                child = (None, prefix + decl[1])
        elif (owner and header.startswith("[") and (method := _METHOD.search(header))
              and _TEST.search(header, 0, method.start() + 1)):
            owners.add(owner)
        if token[0] == "{":
            scopes.append(child)
    return owners if len(scopes) == 1 else set()
