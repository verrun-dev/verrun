"""The extra proof for an approved change to the only test in an existing RED selection."""
from pathlib import PurePosixPath

from ..test_selectors import selected_failure

JVM_ASSERTIONS = {"org.opentest4j.AssertionFailedError", "java.lang.AssertionError"}


def selected_cases(task, rule, record, cases):
    """Other selected classes may keep prerequisites running, but cannot supply a passing control."""
    kind = rule.get("selector_kind", "legacy")
    selected = [(case, status) for case, status in cases
                if status != "passed" or selected_failure(task, case, kind)]
    if len(cases) != record.get("tests") or not selected:
        record["passed"] = False
        record.pop("red_tests", None)
        record.pop("single_assertion", None)
        return []
    if len(cases) != len(selected):
        record.update(tests=len(selected), companion_tests=len(cases) - len(selected))
        if record.get("passed") and not task.get("red_file_new") and len(selected) == record["failures"]:
            # The full run proved the marked assertion. Require the same unchanged-source
            # control as a single-test selection before it can count as RED.
            record["passed"] = False
            record.pop("red_tests", None)
            if identity := candidate(task, record["failure_details"], selected):
                record["single_assertion"] = identity
    return selected


def candidate(task, failures, cases):
    """Called only for one correctly marked assertion, with every other RED condition met."""
    updates = task.get("test_updates") or ()
    if len(updates) != 1 or len(cases) != 1 or cases[0][1] != "failure":
        return None
    identity = cases[0][0]
    name = PurePosixPath(updates[0]["path"])
    # Require an explicit assertion type. Generic runner errors are not evidence.
    expected = {".py": {"AssertionError"}, ".java": JVM_ASSERTIONS, ".kt": JVM_ASSERTIONS}
    if failures[0]["type"] not in expected.get(name.suffix, ()):
        return None
    if not identity.get("suite") or not identity.get("name"):
        return None
    return identity


def original_passed(identity, records, cases):
    """One unambiguous, identical test passed on the original source with the original expectation."""
    if len(records) != 1 or cases != [(identity, "passed")]:
        return False
    record = records[0]
    return (record.get("exit_code") == 0 and record.get("tests") == 1
            and record.get("failures") == record.get("errors") == record.get("skipped") == 0
            and not any(record.get(key) for key in ("environment_failure", "integration_status", "reason", "missing")))


def proved(identity, records):
    """Ordinary RED with a passing companion cannot turn into single-test RED during replay."""
    return (len(records) == 1 and records[0].get("tests") == 1 and records[0].get("red_tests") == [identity]
            and records[0].get("original_test") == {"identity": identity, "evidence": "original-test"})
