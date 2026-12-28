"""Describe a failed RED to the test writer without starting a correction or changing state."""
import json

from ..quality import red_file_new


def feedback(record, task, manifest):
    """A test that already passes may mean there is no gap. Permit at most one retry in that case."""
    counted = all(type(record.get(k)) is int for k in ("tests", "failures", "errors"))
    if (counted and record.get("exit_code") == 0 and record["tests"] > 0
            and record["failures"] == record["errors"] == 0 and not record.get("skipped")):
        return "Every test passed before the fix, so the new tests did not reproduce the behavior gap.", 1
    prefix = ""
    if counted and record["tests"] == 0:
        advice = record.get("test_diagnostic") or "Check compilation and test discovery."
        prefix = f"No tests ran. {advice} "
    fields = ("exit_code", "tests", "failures", "errors", "skipped", "failure_details")
    summary = json.dumps({k: record.get(k) for k in fields})
    expectation = ("The RED file is new in this task, so every test in it may fail."
                   if red_file_new(task, manifest) else
                   "The RED file exists in the baseline, so at least one of its tests must pass.")
    reason = (f"{prefix}The RED check did not see the expected failure: {summary}. "
              "Every new test of what the change adds or fixes must fail on an assertion in "
              f"{task.get('red_suite')} whose failure message contains {task.get('red_marker')}, "
              "and at least one must. A test of behavior that stays may pass. No test may be skipped or end "
              f"in an error, and every existing test must pass. {expectation}")
    return reason, None
