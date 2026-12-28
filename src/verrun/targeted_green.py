"""Optional focused check of the implementation using the approved RED command."""
from .build_profiles import build_profile, java_runtimes
from .core import Blocked, json_sha
from .evidence import DEFAULT_FORMAT, InvalidEvidence
from .providers import ProcessFailure
from .quality import build_said, details, expected_red, marked_assertions, red_command
from .test_selectors import selector_file


GATE = "TARGETED-GREEN"
EVIDENCE = "targeted-green"


def selected_file(task, rule):
    suite = task.get("red_suite")
    # Some RED commands run the whole suite and establish ownership from the reports.
    if not suite or not any(token in arg for arg in rule.get("argv", ())
                            for token in ("{suite}", "{class}", "{test_file}")):
        return None
    kind = rule.get("selector_kind", "legacy")
    matches = [path for path in task.get("test_files") or () if selector_file(suite, path, kind)]
    return matches[0] if len(matches) == 1 else None


def accounted_red(accepted, cases, failures):
    """Every original RED case ran exactly once and every failure belongs to that set."""
    wanted = set(map(json_sha, accepted))
    if len(wanted) != len(accepted) or not 0 < failures <= len(wanted):
        return False
    seen = set()
    remaining = 0
    for case, status in cases:
        key = json_sha(case)
        if key not in wanted:
            if status != "passed":
                return False
            continue
        if key in seen or status not in {"passed", "failure"}:
            return False
        seen.add(key)
        remaining += status == "failure"
    return seen == wanted and remaining == failures


def failure(quality, task, workspace, evidence):
    """Return a stop record for a blocked build environment or a fresh test failure."""
    rule = quality.cfg["quality"]["red"]
    argv, reports = red_command(task, rule)
    uses = rule.get("uses", ())
    counts = dict(tests=0, failures=0, errors=0, skipped=0)
    evidence.mkdir(mode=0o700)
    try:
        runtimes = {}
        if "java" in rule:
            quality.check_permit("probe")
            runtimes = (quality.runtimes(workspace, [rule["java"]]) if quality.execution.isolated
                        else java_runtimes(workspace, [rule["java"]], quality.cfg["quality"].get("jdk_homes")))
            if rule["java"] not in runtimes:
                return None
        if quality.cfg["quality"].get("prepare"):
            preparation = evidence / "prepare"
            preparation.mkdir(mode=0o700)
            if stopped := quality.prepare(workspace, preparation):
                return dict(stopped[-1], **counts, targeted_evidence=f"{EVIDENCE}/prepare")
        quality.clear(workspace, [reports])
        result, record = quality.process(argv, workspace, evidence, GATE, quality.runtime(rule, runtimes),
                                         uses)
    except ProcessFailure as error:
        if error.kind != "timeout":
            raise
        return None
    failures = []
    if not record.get("environment_failure"):
        quality.capture_stdout(workspace, rule, result)
        try:
            counts, failures = quality.collect(workspace, reports, evidence, "reports",
                                               report_format=rule.get("report_format", DEFAULT_FORMAT))
        except Blocked as error:
            if not isinstance(error.__cause__, (InvalidEvidence, UnicodeError, FileNotFoundError)):
                raise
        record.update(counts)
        build_profile(argv, uses).after_reports(record, result)
        if quality.docker_unavailable(result, failures):
            record.update(environment_failure=True, integration_status="ENVIRONMENT_FAILURE")
    if record.get("environment_failure"):
        return dict(record, **counts, passed=False, targeted_evidence=EVIDENCE,
                    build_said=build_said(argv, uses, result))
    if counts["tests"] > 0 and counts["failures"] + counts["errors"] > 0:
        # Partial progress can route a failed check, never count as GREEN evidence.
        accepted = task.get("red_tests")
        # The accepted identity already carries the original pass for a single approved update.
        single = (accepted and len(accepted) == 1 and counts["tests"] == 1 and task.get("test_updates")
                  and marked_assertions(result, counts, failures, task, rule))
        if (accepted and (single or expected_red(result, counts, failures, task, rule))
                and accounted_red(accepted, quality.cases.get("reports", []), len(failures))):
            record["red_passed"] = len(accepted) - len(failures)
        return dict(record, passed=False, targeted_evidence=EVIDENCE,
                    failure_details=[details(item) for item in failures[:10]])
    return None
