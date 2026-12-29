"""Distinguish a known regression from missing evidence in a combined build."""
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .quality import red_command
from .targeted_green import accounted_red
from .verification_coverage import INTEGRATION_PATTERN, explicit_integrations

UNIT_FAILURE = "UNIT_TEST_FAILURE"
COMPILE_FAILURE = "COMPILATION_FAILURE"


def needs_compile_baseline(records):
    """Wait for the already running original build only for an isolated production compiler error."""
    failed = [record for record in records if not record["passed"]]
    if len(failed) != 1:
        return False
    record, = failed
    return (record.get("production_compile_failure") is True and record.get("exit_code") == 1
            and record.get("tests") == 0 and not record.get("environment_failure"))


def known_compile_failure(coverage, checks, records):
    """Only the same combined check with a verified baseline can justify a correction."""
    if coverage.skip_override or not needs_compile_baseline(records):
        return False
    record = next(item for item in records if not item["passed"])
    check = next((item for item in checks if item["name"] == record["gate"]), None)
    return bool(record.get("compile_baseline") and check
                and check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
                and set(coverage.required.values()).issubset(check.get("reports", {}).values()))


def known_unit_failure(task, options, accepted, coverage, checks, records, cases, evidence):
    """Identify a correction target only. A failed command can never prove integration."""
    failed = [record for record in records if not record["passed"]]
    if len(failed) != 1 or not accepted or coverage.skip_override:
        return None
    record, = failed
    check = next((item for item in checks if item["name"] == record["gate"]), None)
    if not check or check.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT:
        return None
    rule = options["red"]
    if (record.get("exit_code") != rule.get("exit_code", 1) or not record.get("exit_code")
            or not record.get("expected_output", True) or record.get("environment_failure") or record.get("missing")):
        return None
    reports = check.get("reports", {})
    if (reports.keys() != record.get("reports", {}).keys()
            or not set(coverage.required.values()).issubset(reports.values())):
        return None
    _, unit = red_command(task, rule)
    if unit in explicit_integrations(options) or INTEGRATION_PATTERN.search(unit):
        return None
    details = record.get("failure_details", ())
    types = rule.get("failure_types")
    if not details or any(item["kind"] != "failure" or types and item["type"] not in types for item in details):
        return None

    target = None
    for label, pattern in reports.items():
        counts = record["reports"][label]
        key = report_key(record["gate"], label)
        if (counts["errors"] or counts["skipped"] or counts["tests"] <= 0
                or not (evidence / (key + ".digests.json")).is_file()):
            return None
        if counts["failures"]:
            if (target or pattern != unit or counts["failures"] != len(details)
                    or not accounted_red(accepted, cases.get(key, ()), counts["failures"])):
                return None
            target = f"{record['gate']}/{label}"
        elif any(case in accepted for case, _ in cases.get(key, ())):
            # The same approved identity cannot also pass in a different group.
            return None
    return target
