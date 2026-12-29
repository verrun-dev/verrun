"""Distinguish a known regression from missing evidence in a combined build."""
from .evidence import CaseId, DEFAULT_FORMAT
from .evidence.groups import report_key
from .evidence.inventory import method_id
from .quality import red_command
from .targeted_green import accounted_red
from .test_selectors import own_test
from .verification_coverage import INTEGRATION_PATTERN, explicit_integrations, integration_groups

UNIT_FAILURE = "UNIT_TEST_FAILURE"
COMPILE_FAILURE = "COMPILATION_FAILURE"
TEST_FAILURE = "INTEGRATION_TEST_FAILURE"
CORRECTABLE = (UNIT_FAILURE, COMPILE_FAILURE, TEST_FAILURE)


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


def _combined_failure(coverage, checks, records):
    """Only a single failed JUnit check covering every required group can explain this stop."""
    failed = [record for record in records if not record["passed"]]
    if len(failed) != 1 or not coverage.required or coverage.skip_override:
        return None
    record, = failed
    check = next((item for item in checks if item["name"] == record["gate"]), None)
    if (not check or check.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT or record.get("exit_code") != 1
            or not record.get("expected_output", True) or record.get("environment_failure") or record.get("missing")):
        return None
    reports = check.get("reports", {})
    if reports.keys() != record.get("reports", {}).keys() or not set(coverage.required.values()) <= set(reports.values()):
        return None
    return record, reports


def _failed_groups(record, cases, types):
    """Quality.check collects details in report order, capped at ten. Never guess a truncated identity."""
    details = record.get("failure_details", ())
    offset, groups = 0, {}
    for label, counts in record["reports"].items():
        key = report_key(record["gate"], label)
        ran = cases.get(key, ())
        if counts["skipped"] or len(ran) != counts["tests"]:
            return None
        broken = [case for case, status in ran if status in {"failure", "error"}]
        if len(broken) != counts["failures"] + counts["errors"]:
            return None
        if not broken:
            continue
        end = offset + len(broken)
        failures = details[offset:end]
        if len(failures) != len(broken):
            return None
        # Exceptions can mean a lost service. Require a passing neighbour in this very group.
        if len(broken) == len(ran) and any(item["kind"] != "failure" or types and item["type"] not in types
                                           for item in failures):
            return None
        groups[label] = list(zip(broken, failures))
        offset = end
    return groups if offset == len(details) else None


def mark_test_failure(options, coverage, checks, records, cases, accepted, evidence):
    """Identify a possible regression before deciding whether to wait for the original build."""
    combined = _combined_failure(coverage, checks, records)
    if not combined:
        return
    record, reports = combined
    groups = _failed_groups(record, cases, options.get("red", {}).get("failure_types"))
    if not groups:
        return
    integrations = integration_groups(options, coverage.required.values())
    if not integrations or any(reports[label] not in integrations for label in groups):
        return
    if any(not counts["tests"] for counts in record["reports"].values()):
        return
    passed, failed = [], []
    for label, counts in record["reports"].items():
        key = report_key(record["gate"], label)
        if counts["tests"] and not (evidence / (key + ".digests.json")).is_file():
            return
        for case, status in cases.get(key, ()):
            (passed if status == "passed" else failed).append(case)
    if any(case in passed for case in failed):
        return
    if any((passed + failed).count(case) != 1 for case in accepted or ()):
        return
    record["test_failure"] = TEST_FAILURE


def explained_by_candidate(task, record, baseline, cases):
    """Require a passing baseline in the same group, unless the failed test is in a task-owned file."""
    groups = _failed_groups(record, cases, None)
    if not groups:
        return False
    for label, failures in groups.items():
        known = baseline.get(report_key(record["gate"], label), {})
        for case, detail in failures:
            identity = CaseId(case["module"], case["suite"], case["class"], case["name"])
            if not own_test(task, detail) and method_id(identity) not in known:
                return False
    return True
