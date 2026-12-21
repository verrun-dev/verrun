"""Identify JVM test report requirements and assess the evidence collected by check."""
from dataclasses import dataclass, field

from .evidence import DEFAULT_FORMAT
from .build_profiles import describe_repository_coverage
from .technologies._pom import SKIP_PROPERTY
from .technologies._jvm_coverage import (REPORT_SETUP,
                                         keeps_integration_enabled, removes_integration_reports)

HEADING = "VERRUN · Repository verification"


@dataclass
class Coverage:
    signals: list[str] = field(default_factory=list)
    required: dict[str, str] = field(default_factory=dict)
    problem: str | None = None
    skip_override: list[str] = field(default_factory=list)

    def setup_problem(self, checks):
        if self.problem:
            return self.problem
        for pattern in self.skip_override:
            if not any(pattern in check.get("reports", {}).values() and keeps_integration_enabled(check)
                       for check in checks):
                return SKIP_PROPERTY
        reports = {pattern for check in checks if check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
                   for pattern in check.get("reports", {}).values()}
        missing = [pattern for pattern in self.required.values() if pattern not in reports]
        if missing:
            return REPORT_SETUP + ", ".join(missing)
        return None

    def describe(self, status, problem=None):
        return {"status": status, "signals": self.signals, "required_reports": self.required, "problem": problem}


def repository(root, names):
    from .proposal_runtime import build_metadata_reader
    names = set(names)
    return describe_repository_coverage(names, build_metadata_reader(root, names), Coverage())


def clean_group(group):
    return group["files"] and group["tests"] > 0 and not any(group[key] for key in ("failures", "errors", "skipped"))


def evidence_problem(coverage, checks, configured):
    clean = {group["pattern"] for check in checks if check["ran"] and check["passed"]
             and configured[check["name"]].get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
             for group in check["groups"] if clean_group(group)
             and (group["pattern"] not in coverage.skip_override or keeps_integration_enabled(configured[check["name"]]))}
    missing = [pattern for pattern in coverage.required.values() if pattern not in clean]
    if missing:
        return "Required test evidence is missing or did not pass for " + ", ".join(missing)
    return None


def text(result):
    lines = [HEADING, f"  {result['status']}"]
    lines.extend(f"  {signal}" for signal in result["signals"])
    lines.extend(f"  {label} · {pattern}" for label, pattern in result["required_reports"].items())
    if result["problem"]:
        lines.append(f"  {result['problem']}")
    return "\n".join(lines)
