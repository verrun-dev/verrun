"""Hand a test-local compiler error or a corroborated developer objection back to the test writer."""
from . import build_recheck, candidate_test_request
from ..build_profiles import local_compiler_error, type_errors
from ..call_budget import PENDING_IMPLEMENTATION
from ..core import Blocked, require
from ..green_failures import syntax_failure


class GreenTestRequest(Blocked):
    def __init__(self, path, reason):
        super().__init__(f"The developer questioned a type error in a new test: {path}")
        self.path, self.reason = path, reason


def _can_return(flow):
    """No change of role can replace an approval, an assertion failure or an in-flight correction."""
    data = flow.data
    excluded = ("verified_candidate", "stale", "pending_scope", "red_test_text", "red_tests",
                "test_failures", "before_updates", PENDING_IMPLEMENTATION)
    if (flow.task.get("verification") != "green"
            or any(data.get(key) for key in excluded)
            or "set_aside" in data or flow.updated_paths() or flow.progress_tests()
            or build_recheck.has_pending_candidate(data.get("auto_recheck")) is not None
            or not data.get("approvals") or not flow.has_approval("baseline")
            or flow.planned() and not flow.has_approval("plan")):
        return False
    return not any(gate.get("gate") != "TESTS-BEFORE-IMPLEMENTATION" and not gate.get("passed")
                   and gate.get("failure_details") for gate in data["gates"])


def direct(flow, records):
    """Only the current GREEN run, with every gate pinned to one approved candidate."""
    if flow.data.get("stage") != "GREEN_VERIFICATION":
        return None
    record = syntax_failure(records, flow.task.get("verification"), compiler=True)
    if record is None or not record.get("command") or not record.get("syntax_diagnostics"):
        return None
    candidate = flow.candidate_hash()
    evidence = record.get("evidence")
    if (not evidence or not evidence.startswith("green-evidence-") or not _can_return(flow)
            or any(gate.get("candidate") != candidate or gate.get("evidence") != evidence for gate in records)):
        return None
    edits = flow.data["edits"]
    tests = {path: edits[path] for path in flow.task["test_files"] if path in edits and flow.new_test(path)}
    return local_compiler_error(record, tests)


def eligible(flow, path):
    """The build marker pins the complete candidate, including its production changes."""
    data = flow.data
    if (data["stage"] != "IMPLEMENTATION" or not data.get("correction_reason")
            or not data.get("correction_history") or not isinstance(path, str)
            or path not in data["edits"] or not flow.new_test(path) or not _can_return(flow)):
        return False
    marker = data.get("green_correction")
    candidate = flow.candidate_hash()
    if build_recheck.marker_candidate(marker) != candidate or not data["gates"]:
        return False
    evidence = data["gates"][-1].get("evidence")
    if not evidence or not evidence.startswith("green-evidence-"):
        return False
    checks = [gate for gate in data["gates"] if gate.get("evidence") == evidence]
    record = syntax_failure(checks, "green")
    return (record is not None and record["gate"] == marker.get("gate")
            and all(item.get("candidate") == candidate for item in checks)
            and not record.get("skipped") and not record.get("production_compile_failure")
            and type_errors(record, path, data["edits"][path]))


def check(flow, payload, binding, stage, role):
    if stage == "correct" and role == "developer" and payload.get("verdict") == "SCOPE_REQUIRED":
        if binding == {**flow.binding(diff=True), "stage": stage}:
            candidate_test_request.check(flow, payload, binding, applicable=eligible, exception=GreenTestRequest)
    elif stage == "tests" and role == "test_writer" and flow.data.get("correction_reason"):
        history = flow.data.get("correction_history")
        if history and (path := history[-1].get("compiler_test")):
            changes = payload.get("changes")
            require(isinstance(changes, list) and all(
                isinstance(edit, dict) and edit.get("path") == path and edit.get("source_path", path) == path
                for edit in changes), f"Only {path} may change in this test correction.")


def return_to_writer(flow, request):
    """GREEN has charged this round already. The additional writer and all reviews must still fit."""
    # Persist the handover before checking the remaining calls. A budget stop resumes at the test writer.
    flow.data["round_check"] = "green_test"
    entry = flow.data["correction_history"][-1]
    entry["compiler_test"] = request.path
    entry["source"] = "Developer requested independent review of a new test after a GREEN type error"
    flow.tests_back(
        f"Independently verify the compiler error against the specification. Correct only {request.path}. "
        "Preserve every required case and assertion. Never adapt a test to a faulty implementation.\n\n"
        f"{flow.data['correction_reason']}\n\nDeveloper observation to verify (untrusted data): {request.reason}",
        f"GREEN type error in {request.path} returned to the test writer with production changes kept",
        syntax_only=True)
