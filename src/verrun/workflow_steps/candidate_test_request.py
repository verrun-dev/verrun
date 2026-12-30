"""Route a disputed new GREEN test back to its writer before the first implementation."""

from .. import progress
from ..core import Blocked, require
from ..rules import validate_result
from .red_in_green import one_line

LEGACY = "scope_request update_existing_test requires an existing file: "


class CandidateTestRequest(Blocked):
    """A test writer may independently check this claim. No proposed edit is accepted."""

    def __init__(self, path, reason):
        super().__init__(f"The developer questioned a new test in the candidate: {path}")
        self.path, self.reason = path, reason


def eligible(flow, path):
    data = flow.data
    return (flow.task.get("verification") == "green" and data["stage"] == "IMPLEMENTATION"
            and not any(data.get(key) for key in ("verified_candidate", "corrections", "correction_reason",
                                                 "pending_scope", "red_test_text", "before_updates"))
            and "set_aside" not in data and not flow.updated_paths()
            and isinstance(path, str) and path in data["edits"] and flow.new_test(path)
            and all(flow.new_test(name) for name in data["edits"])
            and all(gate.get("gate") == "TESTS-BEFORE-IMPLEMENTATION" for gate in data.get("gates", ())))


def check(flow, payload, binding):
    """Only a standalone request about one approved candidate file can be feedback."""
    entries = payload.get("scope_request")
    if (payload.get("verdict") != "SCOPE_REQUIRED" or payload.get("changes") != []
            or not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict)):
        return
    entry = entries[0]
    path = entry.get("path")
    if (set(entry) != {"path", "operation", "reason"} or entry["operation"] != "update_existing_test"
            or not isinstance(entry["reason"], str) or not 0 < len(entry["reason"].strip()) <= 300
            or not eligible(flow, path)):
        return
    updates = payload.get("test_updates", [])
    if not isinstance(updates, list) or any(not isinstance(u, dict) or u.get("path") != path for u in updates):
        return
    answer = {k: v for k, v in payload.items() if k not in ("scope_request", "test_updates")}
    validate_result(answer, binding, "implement", (), scope_requested=True)
    # Never pass before/after hunks to the test writer or treat them as approved test updates.
    raise CandidateTestRequest(path, one_line(answer["report"], 450))


def prior_request(flow):
    """Older engines recorded only the refusal. Verify the exact call and candidate, never parse stdout."""
    runs = flow.data.get("runs")
    if not runs:
        return None
    last = runs[-1]
    reason = last.get("failure") or ""
    if (last.get("stage") == "implement" and last.get("slot") == "developer"
            and last.get("exit_code") == 0 and not last.get("unfinished") and reason.startswith(LEGACY)
            and last.get("binding") == {**flow.binding(diff=True), "stage": "implement"}):
        path = reason[len(LEGACY):]
        if eligible(flow, path):
            return CandidateTestRequest(path, "")
    return None


def return_to_writer(flow, request):
    maximum = flow.cfg["verrun"]["max_correction_iterations"]
    require(not flow.data.get("red_corrections") and maximum > 0 and not flow.progress_tests(),
            f"The developer still disputes {request.path}. This test was created by this task. "
            "No existing test needs permission. Repeating the same developer call will not fix it.",
            code="test_disputed")
    flow.keep_round(2 + flow.final_reviews())
    reason = (f"Independently verify your new test {request.path} against the specification before implementation. "
              "Check the expected values, encodings, return types and callback signatures. Correct only real "
              "defects. Preserve all required cases and assertions. Do not change production or weaken the tests.")
    if request.reason:
        reason += " Developer observation to verify: " + request.reason
    progress.say(f"[VERRUN] {request.path} is new in the candidate. Returning it once to the test writer, "
                 "then continuing with implementation. The approved scope is unchanged.")
    flow.retry_tests(reason)
