"""Identify JVM test report requirements and assess the evidence collected by check."""
import re
from dataclasses import dataclass, field

from .evidence import DEFAULT_FORMAT
from .verification import skips
from .evidence.groups import report_key
from .build_profiles import describe_repository_coverage

HEADING = "VERRUN · Repository verification"


@dataclass
class Coverage:
    signals: list[str] = field(default_factory=list)
    required: dict[str, str] = field(default_factory=dict)
    problem: str | None = None
    skip_override: list[str] = field(default_factory=list)

    def setup_problem(self, checks):
        from .technologies._jvm_coverage import REPORT_SETUP, keeps_integration_enabled
        from .technologies._pom import SKIP_PROPERTY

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


def repository(root, names, *, read=None):
    from .proposal_runtime import build_metadata_reader
    names = set(names)
    return describe_repository_coverage(names, read or build_metadata_reader(root, names), Coverage())


def clean_group(group):
    return group["files"] and skips.passing_group(group, allow_skipped=group.get("skips_allowed") is True)


def evidence_problem(coverage, checks, configured):
    from .technologies._jvm_coverage import keeps_integration_enabled

    clean = {group["pattern"] for check in checks if check["ran"] and check["passed"]
             and configured[check["name"]].get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
             for group in check["groups"] if clean_group(group)
             and (group["pattern"] not in coverage.skip_override or keeps_integration_enabled(configured[check["name"]]))}
    missing = [pattern for pattern in coverage.required.values() if pattern not in clean]
    if missing:
        return "Required test evidence is missing or did not pass for " + ", ".join(missing)
    return None


INTEGRATION_GATE = "INTEGRATION-EVIDENCE"
# Discover arbitrary test tasks, but never infer integration proof from a unit-only variant.
INTEGRATION_PATTERN = re.compile(r"(?:^|/)(?:failsafe-reports|test-results/(?:integrationTest|intTest))/")
EXTRA_TEST_PATTERN = re.compile(r"(?:^|/)test-results/(?!test/)[a-zA-Z0-9_][a-zA-Z0-9_.-]*/")
DOCKER_UNAVAILABLE = re.compile(
    r"could not find a valid Docker environment|previous attempts to find a Docker environment failed|"
    r"cannot connect to the Docker daemon|Docker daemon is not running|Docker is not available|"
    r"permission denied while trying to connect to the Docker daemon|"
    r"(?:ClassNotFoundException|NoClassDefFoundError):\s*org[./]testcontainers[./]|"
    r"(?:Cannot run program |command not found:? )[\"']?docker|docker: (?:command )?not found", re.I)


def explicit_integrations(options):
    return set(options.get("integration_reports", ())).union(
        report for row in options.get("module_layout", ()) for report in row.get("integration_reports", ()))


def integration_groups(options, required):
    return explicit_integrations(options) | {report for report in required if INTEGRATION_PATTERN.search(report)}


def migration_problem(options, required, paths):
    """Each migration needs a report from its own module or one of its consumers."""
    from .kernel.config_primitives import module_consumers, module_for

    tested = {module_for(options, report) for report in integration_groups(options, required)}
    for module in sorted({module_for(options, name) for name in paths}):
        if module and tested.isdisjoint(module_consumers(options, {module})):
            hint = f"Configure integration_reports for {module} or a module that depends on it"
            if "" in tested:
                hint += f". A root report has no module owner. Use a path under {module}/ or its consumer"
            return hint
    return None


def integration_requirements(found, options, *, migration=False):
    from .technologies._jvm_coverage import INTEGRATION_SIGNALS

    declared = (pattern for check in options["checks"] for pattern in check.get("reports", {}).values())
    reports = integration_groups(options, declared)
    for pattern in sorted(reports - set(found.required.values())):
        found.required[pattern] = pattern
    signals = INTEGRATION_SIGNALS | {"Testcontainers dependency"}
    units = {report for row in options.get("module_layout", ()) for report in row.get("unit_reports", ())}
    if conflict := units & reports:
        found.problem = found.problem or "A unit group cannot also verify integration: " + ", ".join(sorted(conflict))
    has_integration = bool(reports) or any(INTEGRATION_PATTERN.search(pattern) for pattern in found.required.values())
    active = migration or bool(options.get("migrations")) or has_integration or bool(signals.intersection(found.signals))
    if active and not has_integration:
        found.problem = found.problem or "Register required integration_reports or configure IT discovery"
    # Do not turn an ordinary unit failure into an integration stop. Only a missing
    # required unit group needs this gate in a build without integration tests.
    return active or bool(found.problem or found.required and found.setup_problem(options["checks"]))


def first_failure(records):
    """Only the redacted diagnostics already recorded by Quality. Never infer an expected value."""
    for record in records:
        if record.get("passed"):
            continue
        for failure in record.get("failure_details", ()):
            name = ".".join(filter(None, (failure.get("class") or failure.get("suite"), failure.get("test"))))
            if name:
                message = " ".join((failure.get("message") or "").split())
                return f"Failed: {name}" + (f" · {message}" if message else "")
    return ""


def task_coverage(root, options, manifest, edits, task, *, migration=False):
    """Keep the approved report obligations even if the candidate removes their declaration."""
    from .proposal_runtime import build_metadata_reader
    from .technologies._jvm_coverage import integration_input

    names = {name for name, entry in manifest.items() if entry["kind"] != "M"}
    reports = explicit_integrations(options)
    relevant = migration or any(integration_input(name) for name in edits)
    if not (relevant or task.get("production_changed") or reports and edits):
        return None
    approved = repository(root, names)
    proposed_names = (names | set(edits)) - {name for name, text in edits.items() if text is None}
    read = build_metadata_reader(root, proposed_names)
    proposed = repository(root, proposed_names, read=lambda name: edits[name] if name in edits else read(name))
    required = set(approved.required.values()) | set(proposed.required.values())
    found = Coverage(sorted(set(approved.signals) | set(proposed.signals)),
                     {pattern: pattern for pattern in sorted(required)}, approved.problem or proposed.problem,
                     sorted(set(approved.skip_override) | set(proposed.skip_override)))
    if not integration_requirements(found, options, migration=migration):
        return None
    if migration and not found.problem:
        from .kernel.config_primitives import complete_layout
        if complete_layout(options):
            from .migrations import registered_scope
            paths = registered_scope(root, options, manifest, planned=task.get("implementation_files") or (),
                                     edits=edits or None)
            found.problem = migration_problem(options, found.required.values(), paths)
    return found


def task_evidence(coverage, checks, records, evidence):
    """Use only reports collected for this candidate by a permitted, successful check."""
    from .technologies._jvm_coverage import keeps_integration_enabled

    configured = {check["name"]: check for check in checks}
    required = set(coverage.required.values())
    if any(record.get("environment_failure") or record.get("missing") and
           required.intersection(configured.get(record["gate"], {}).get("reports", {}).values())
           for record in records):
        return "ENVIRONMENT_FAILURE", "The integration build environment is unavailable"
    clean = set()
    for record in records:
        check = configured.get(record["gate"])
        if not check or not record["passed"] or record.get("exit_code") != 0:
            continue
        if check.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT:
            continue
        for label, counts in record.get("reports", {}).items():
            pattern = check["reports"][label]
            if (skips.passing_group(counts, allow_skipped=record.get("skips_allowed") is True)
                    and (evidence / (report_key(record["gate"], label) + ".digests.json")).is_file()
                    and (pattern not in coverage.skip_override or keeps_integration_enabled(check))):
                clean.add(pattern)
    missing = sorted(required - clean)
    if missing:
        first = first_failure(records)
        reason = "Required integration reports did not prove passing tests: " + ", ".join(missing)
        return "MISSING_EVIDENCE", f"{first}. {reason}" if first else reason
    return "VERIFIED", None


def text(result):
    lines = [HEADING, f"  {result['status']}"]
    lines.extend(f"  {signal}" for signal in result["signals"])
    lines.extend(f"  {label} · {pattern}" for label, pattern in result["required_reports"].items())
    if result["problem"]:
        lines.append(f"  {result['problem']}")
    return "\n".join(lines)
