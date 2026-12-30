"""One complete GREEN for the same candidate at final review and final approval."""

from . import checkpoints, commit
from . import verification_coverage as coverage
from .core import Blocked, require, safe_path
from .quality import Quality, required
from .verification import jvm_abi


def require_owner_tests(data, candidate):
    """Fail closed when the owner is the only reviewer, including on a resumed approval."""
    require(not any(k in data for k in ("final_review", "security_final_review", "blocking_review"))
            and not data.get("finding_registry", {}).get("final")
            and not any(item.get("progress_tests") for item in data.get("correction_history", ())),
            "An existing review cannot be replaced with owner-only approval")
    require(commit.candidate_evidence(data, candidate)["tests"] > 0,
            "Approval without model review needs passing GREEN tests for this candidate", code="missing_evidence")


def require_approved_green(flow):
    """Approve the recorded build, even from a different terminal. Do not run or probe a build here."""
    data = flow.data
    candidate = data["verified_candidate"]
    try:
        records = commit.green_records(data, candidate)
    except (AttributeError, KeyError, TypeError) as error:
        raise Blocked("Incomplete GREEN records at final approval", code="missing_evidence") from error
    require(records, "No passing GREEN recorded for the verified candidate", code="missing_evidence")
    require(all(isinstance(record.get("gate"), str) and record["gate"] for record in records),
            "Missing check name in GREEN evidence", code="missing_evidence")
    folder = records[0]["evidence"]
    live = [r for r in data.get("gates", []) if r.get("evidence") == folder]
    latest = next((r for r in reversed(data.get("gates", [])) if r.get("candidate") == candidate
                   and str(r.get("evidence")).startswith("green-evidence-")), None)
    require((not live or live == records) and (not latest or latest["evidence"] == folder),
            "Live GREEN records differ from the checkpoint", code="missing_evidence")
    if not isinstance(flow.quality, Quality):
        return
    checkpoint = next((entry for entry in data.get("quality_checkpoints", {}).values()
                       if entry.get("records") == records and checkpoints.current(entry, data["policy_hash"])), None)
    require(checkpoint, "No matching GREEN checkpoint for final approval", code="missing_evidence")
    # Only live reviews can explain an optional, unavailable Java runtime.
    options = flow.cfg["quality"]
    missing = {r["gate"] for r in records if r.get("missing")}
    optional = bool(live and missing and not options.get("require_all_java_versions")
                    and missing <= {check["name"] for check in options["checks"] if check.get("java")})
    flow.checked_quality_records(checkpoint, stage="green", candidate=candidate, passing=not optional)
    checked_green(flow, folder, records, True)
    for record in records:
        if not record["gate"].startswith("DIFF-"):
            flow.gate_line(record, True)


def checked_green(flow, folder, records, real):
    """Apply the same coverage and completeness checks at review and final approval."""
    names = [record["gate"] for record in records]
    diffs = sum(name.startswith("DIFF-") for name in names)
    directory = safe_path(flow.state.directory, folder)
    edits = flow.data["edits"]
    migration = flow.migration_gate(edits)
    if integration := flow.integration_coverage(edits, migration=migration):
        checks = [check for check in flow.cfg["quality"]["checks"] if required(check, flow.task)]
        require(not (problem := integration.setup_problem(checks)), f"CONFIGURATION_REQUIRED: {problem}")
        status, problem = coverage.task_evidence(integration, checks, records, directory)
        require(coverage.INTEGRATION_GATE in names and status == "VERIFIED",
                f"MISSING_EVIDENCE: {problem or 'integration verification gate is missing'}")
    complete = len(names) == len(set(names)) and directory.is_dir()
    if real:
        options = flow.cfg["quality"]
        expected = {check["name"] for check in options["checks"] if required(check, flow.task)}
        expected.update(entry["name"] for entry in options.get("derived", []))
        for check in options["checks"]:
            if check["name"] in expected and jvm_abi.TOKEN in check["argv"]:
                gate = next((r for r in records if r["gate"] == check["name"]), {})
                proof = gate.get("binary_evidence")
                require(jvm_abi.valid(proof) and gate.get("command") == check["argv"] and gate.get("passed") is True
                        and gate.get("exit_code") == 0 and not gate.get("reason")
                        and jvm_abi.recorded(directory, check["name"], proof),
                        f"{check['name']}: missing or changed binary evidence. Run the build again.",
                        code="missing_evidence")
        complete = complete and expected <= set(names) and diffs == len(flow.data["edits"]) and all(
            (directory / f"{record['gate']}.stdout.log").is_file() for record in records if record.get("command"))
    require(complete, f"GREEN evidence {folder} is missing or inconsistent with the verified candidate; "
                      "inspect the local evidence")
    return folder, records, diffs
