"""Identify JVM test report requirements and assess the evidence collected by check."""
from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re

from .evidence.junit import DEFAULT_FORMAT
from .technologies._pom import (FAILSAFE, SKIP_LITERAL, SKIP_PROPERTY, descriptor, maven_layout, maven_reports,
                                module_tests)

HEADING = "VERRUN · Repository verification"
GRADLE_IT = "build/test-results/integrationTest/TEST-*.xml"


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
            return "Configure a separate JUnit report group for " + ", ".join(missing)
        return None

    def describe(self, status, problem=None):
        return {"status": status, "signals": self.signals, "required_reports": self.required, "problem": problem}


def keeps_integration_enabled(check):
    argv = check.get("argv", [])
    if not argv or PurePosixPath(argv[0]).name not in {"mvn", "mvnw"}:
        return False
    return [arg for arg in argv[1:] if arg == "-DskipITs" or arg.startswith("-DskipITs=")] == ["-DskipITs=false"]


def repository(root, names):
    """Read only inventoried build descriptors."""
    from .proposal_runtime import build_metadata_reader
    from .technologies.gradle import GRADLE_BUILDS, GRADLE_REPORTS, GRADLE_SETTINGS, gradle_modules, gradle_signals

    names = set(names)
    read = build_metadata_reader(root, names)
    found = Coverage()
    try:
        if "pom.xml" in names:
            projects = maven_layout(names, read)
            found.signals.append("Maven Surefire")
            if any(project.testcontainers for project in projects.values()):
                found.signals.append("Testcontainers dependency")
            if any(project.failsafe for project in projects.values()):
                found.signals.append("Maven Failsafe")
            if any(project.skip_its == "literal" for project in projects.values()):
                found.problem = SKIP_LITERAL
            found.skip_override = [base + FAILSAFE for base, project in projects.items()
                                   if project.skip_its == "property"]
            found.required.update(maven_reports(projects, names))
        settings = sorted(names.intersection(GRADLE_SETTINGS))
        builds = sorted(names.intersection(GRADLE_BUILDS))
        if settings or builds:
            found.signals.append("Gradle test")
            if len(settings) > 1 or len(builds) > 1:
                raise ValueError("its Gradle build has competing descriptors and needs manual report configuration")
            settings_text = descriptor(read, settings[0]) if settings else ""
            modules = gradle_modules(settings_text)
            if isinstance(modules, str):
                raise ValueError(modules)
            scripts = builds + [f"{module}/{name}" for module in modules for name in GRADLE_BUILDS
                                if f"{module}/{name}" in names]
            if "gradle/libs.versions.toml" in names:
                scripts.append("gradle/libs.versions.toml")
            texts = {name: descriptor(read, name) for name in scripts}
            integration, containers = gradle_signals([settings_text, *texts.values()], names)
            if containers and "Testcontainers dependency" not in found.signals:
                found.signals.append("Testcontainers dependency")
            if integration:
                found.signals.append("Gradle integrationTest")
                bases = ["", *(module + "/" for module in modules)]
                it_bases = [base for base in bases if module_tests(names, base, "src/integrationTest/")
                            or gradle_signals([texts.get(base + name, "") for name in GRADLE_BUILDS], ())[0]]
                if not it_bases or (modules and "" in it_bases):
                    raise ValueError("Gradle integrationTest needs manual report configuration for its projects")
                unit_bases = [base for base in bases if module_tests(names, base, "src/test/")] or it_bases
                found.required.update({base.replace("/", "-") + "gradle-unit": base + GRADLE_REPORTS
                                       for base in unit_bases})
                found.required.update({base.replace("/", "-") + "gradle-integration": base + GRADLE_IT
                                       for base in it_bases})
    except ValueError as error:
        found.problem = found.problem or str(error)
    return found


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


def removes_integration_reports(accepted, proposed):
    """Protect accepted integration coverage even when a declaration cannot be found statically."""
    today = {check["name"]: set(check.get("reports", {}).values()) for check in proposed}
    return any(re.search(r"(?:^|/)(?:failsafe-reports|test-results/integrationTest)/", pattern)
               and pattern not in today[check["name"]]
               for check in accepted if check["name"] in today for pattern in check.get("reports", {}).values())


def text(result):
    lines = [HEADING, f"  {result['status']}"]
    lines.extend(f"  {signal}" for signal in result["signals"])
    lines.extend(f"  {label} · {pattern}" for label, pattern in result["required_reports"].items())
    if result["problem"]:
        lines.append(f"  {result['problem']}")
    return "\n".join(lines)
