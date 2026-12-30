"""Classify saved check results without modifying a task or its evidence."""
import re

from .quality import BUILD_SAID_CHARACTERS, BUILD_SAID_LINES, own_test


def own_assertions(task, failing):
    """Every reported failure must be an assertion in one of the task's tests."""
    return (bool(failing) and all(own_test(task, test) for test in failing)
            and all(test.get("type", "").rsplit(".", 1)[-1] in {"AssertionError", "AssertionFailedError"}
                    for test in failing))


def syntax_failure(records, verification, *, compiler=False):
    """Return the sole failed build with complete pre-report evidence, if eligible for a syntax check."""
    failed = [item for item in records if not item["passed"] and not item.get("reason")]
    if len(failed) != 1 or verification != "green":
        return None
    record = failed[0]
    # A capped summary may omit another diagnostic, including a production error.
    if diagnostics := record.get("syntax_diagnostics"):
        record = {**record, "build_said": diagnostics}
    said = record.get("build_said") or []
    if (record.get("diagnostics_complete") is not True or not said
            or not record.get("syntax_diagnostics") and (
                len(said) >= BUILD_SAID_LINES or len("\n".join(said)) >= BUILD_SAID_CHARACTERS)):
        return None
    # A standalone compiler may have no reports. TypeScript also uses exit code 2
    # for diagnostics with output emitted. The compiler adapter checks the specific code.
    standalone = compiler and "tests" not in record and record.get("reports") == {}
    if (record.get("exit_code") not in ((1, 2) if compiler else (1,))
            or (not standalone and record.get("tests") != 0) or record.get("failure_details")
            or record.get("failures") or record.get("errors") or record.get("environment_failure")
            or record.get("skipped") or record.get("production_compile_failure")
            or (record.get("baseline") or {}).get("passed") is not True):
        return None
    return record


def failure_signature(records):
    """How checks failed, worded the same for the same failure: no times, addresses, paths of one run or counts."""
    def plain(text):
        text = re.sub(r"(?<![\w.])/(?:[^\s/:]+/)+", "", str(text or ""))  # the folders of an absolute path
        return re.sub(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|0x[0-9a-fA-F]+"
                      r"|(?<=@)[0-9a-f]+\b|\btmp\w+|\d+", "#", text)  # Java prints an object as Type@1b6d3586
    return [[record["gate"], record.get("exit_code"),
             sorted([item.get("suite"), item["test"], item.get("type"), plain(item.get("message"))]
                    for item in record.get("failure_details") or [])] for record in records if not record["passed"]]
