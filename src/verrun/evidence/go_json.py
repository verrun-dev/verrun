"""Read the interleaved event streams of go test -json."""
from dataclasses import dataclass, field
import hashlib
import json
import re

from .types import CaseId, Counts, InvalidEvidence, ReportEvidence, SuiteEvidence, TestCase, counted_suite


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidEvidence("Repeated event key")
    return result


def valid(value):
    return isinstance(value, str) and value and value.isprintable()


def location(package, prefix, name, output):
    """Only a source diagnostic within the declared module can own a RED failure."""
    if not prefix or not (package == prefix or package.startswith(prefix + "/")):
        return None
    files = set(re.findall(r"(?m)^\s*([\w.-]+_test\.go):[0-9]+:", output))
    if len(files) != 1:
        return None
    folder = package[len(prefix):].strip("/")
    return "/".join(part for part in (folder, files.pop()) if part) + "::" + name


@dataclass
class Package:
    name: str
    running: dict = field(default_factory=dict)
    cases: dict = field(default_factory=dict)
    done: bool = False

    def event(self, event, action, module, prefix):
        name = event.get("Test", "")
        if self.done or ("Test" in event and not valid(name)):
            raise InvalidEvidence("Unexpected event after package completion or invalid test")
        if action == "output":
            text = event.get("Output")
            if not isinstance(text, str) or (name and name not in self.running):
                raise InvalidEvidence("Unowned test output")
            if name:
                self.running[name].append(text)
        elif action == "run":
            if not name or name in self.running or name in self.cases:
                raise InvalidEvidence("Missing or repeated test name")
            self.running[name] = []
        elif action in ("pause", "cont"):
            if name not in self.running:
                raise InvalidEvidence("Unknown parallel test")
        elif action in ("pass", "fail", "skip"):
            if not name:
                self.finish(action, module, event.get("FailedBuild"))
                return
            if name not in self.running:
                raise InvalidEvidence("Test outcome without a matching run")
            output = "".join(self.running.pop(name))
            status = {"pass": "passed", "skip": "skipped", "fail": "failure"}[action]
            identity = CaseId(module, self.name, self.name, name)
            if status == "failure":
                if re.search(r"(?m)^\s*(?:panic|fatal error):", output):
                    status = "error"
                self.cases[name] = TestCase(identity, status, action, output[:4000],
                                            location(self.name, prefix, name, output))
            else:
                self.cases[name] = TestCase(identity, status)
        else:
            raise InvalidEvidence("Unsupported test event action")

    def finish(self, action, module, failed_build):
        failed = any(c.status in {"failure", "error"} for c in self.cases.values())
        if (self.running or (action == "skip" and self.cases)
                or (action != "fail" and (failed or failed_build))):
            raise InvalidEvidence("Contradictory package result")
        # A package with no test files can be skipped. A non-test failure
        # (compiler, setup, teardown) must not count as an assertion failure.
        if action == "fail" and (not failed or failed_build):
            identity = CaseId(module, self.name, self.name, "<package>")
            self.cases[None] = TestCase(identity, "error", "package")
        self.done = True

    def suite(self):
        if not self.done:
            raise InvalidEvidence("Incomplete package stream")
        return counted_suite(self.name, self.cases.values())


class GoTestJsonParser:
    def __init__(self, source_prefix=""):
        self.source_prefix = source_prefix

    def parse(self, data: bytes, *, module: str = "") -> ReportEvidence:
        packages, errors = {}, {}
        for line in data.splitlines():
            try:
                event = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object)
            except (ValueError, RecursionError) as error:
                raise InvalidEvidence("Malformed test event") from error
            if not isinstance(event, dict) or not valid(action := event.get("Action")):
                raise InvalidEvidence("Invalid test event")
            if action in ("build-output", "build-fail"):
                path = event.get("ImportPath")
                if not valid(path):
                    raise InvalidEvidence("Invalid build event")
                if action == "build-fail":
                    identity = CaseId(module, path, path, "<build>")
                    errors[path] = SuiteEvidence(path, Counts(1, errors=1), (TestCase(identity, "error", "build"),))
                continue
            package = event.get("Package")
            if not valid(package) or not all(part and part not in (".", "..") for part in package.split("/")):
                raise InvalidEvidence("Invalid package name")
            if action == "start" and package not in packages and "Test" not in event:
                packages[package] = Package(package)
            elif package in packages:
                packages[package].event(event, action, module, self.source_prefix)
            else:
                raise InvalidEvidence("Package must start before test events")
        if not (packages or errors):
            raise InvalidEvidence("No package events")
        suites = tuple(pkg.suite() for pkg in packages.values()) + tuple(errors.values())
        return ReportEvidence(hashlib.sha256(data).hexdigest(), suites)


# Only declarations count. Examples in comments, raw strings or quoted strings never own a test.
_LITERALS = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|`[^`]*`|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
_DECLARED = re.compile(r"(?m)^[ \t]*func\s+(Test(?![a-z])\w*)\s*\(")


def test_targets(prefix, path, text):
    """The built-in profile runs a single Go module. Its package and top-level test identify a file."""
    if not prefix or not path.endswith("_test.go"):
        return set()
    package = "/".join(filter(None, (prefix, path.rpartition("/")[0])))
    names = _DECLARED.findall(_LITERALS.sub(" ", text))
    return {(package, name) for name in names if name != "TestMain"}


def whole_module(rule):
    """Recognise the package-wide RED command. Never infer this from a missing selector alone."""
    return (rule.get("selector_kind") == "file_path" and rule.get("source_prefix")
            and rule.get("argv") == ["go", "test", "-json", "-count=1", "-mod=readonly", "./..."])
