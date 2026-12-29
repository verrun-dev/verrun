"""Describe a refused RED to the test writer without starting a correction or changing state."""
from collections import Counter
import json
import re

from ..evidence.inventory import logical_name
from ..quality import identity_text, red_file_new

CASE = re.compile(r"\[\d+\]")  # a report that names one case of a parameterised test by its number and arguments alone
NO_CHANGES = "The test writer proposed no file changes. Propose changes in the approved tests."
LOST = "Tests that failed in the accepted RED are missing or no longer fail before the fix: "
PUT_BACK = (". Put each one back under the same module, suite, class and name, failing on its own assertion before the "
            "fix, and keep the correction that was asked for.")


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


def lost_tests(accepted, now):
    """The tests of the accepted RED that did not fail again in this one, as a person reads them.

    A case of a parameterised test counts as its method: other arguments are no loss, and one case fewer is."""
    def method(item):
        name = "[]" if CASE.match(item["name"]) else logical_name(item["name"])
        return item["module"], item["suite"], item["class"], name

    left, lost = Counter(method(item) for item in now), []
    for item in accepted:
        if left[method(item)]:
            left[method(item)] -= 1
        else:
            lost.append(identity_text(item))
    return lost


def lost_feedback(lost):
    more = f" and {len(lost) - 10} more" if len(lost) > 10 else ""
    return f"{LOST}{'; '.join(lost[:10])}{more}{PUT_BACK}"


def still_lost(feedback):
    """What the owner reads after an answer without changes to that feedback, or nothing when it was about another matter."""
    names = (feedback or "").partition(LOST)[2].partition(PUT_BACK)[0]
    return f"{LOST}{names}. GREEN does not run without them." if names else ""


def asked_again(feedback):
    """The feedback after an answer without changes. What the writer was asked to correct is still what is wrong: without
    it this answer and each later one would be asked for without a reason."""
    reason = (feedback or "").partition(". ")[2].removeprefix(NO_CHANGES).strip()  # after "Correction 1 of 2"
    return f"{NO_CHANGES} {reason}".strip()
