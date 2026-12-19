"""Immutable attempt storage and conservative re-verification routing.

The decision is not an approval. Fresh RED/GREEN or review routes have to be
executed by the controller before an attempt may be marked VERIFIED.
"""
from dataclasses import dataclass
import json
from copy import deepcopy
from pathlib import Path

from .core import Blocked, State, VerrunError, atomic_write, identity, json_sha, now, require, safe_path, selected, sha
from . import commit
from .commit import compare
from .quality import Quality
from .rules import blocking_findings
from .providers import redact


@dataclass(frozen=True, slots=True)
class Decision:
    route: str
    reason: str


def decide(comparison, test_files, production_files):
    if comparison.get("content") == "match":
        return Decision("reuse_if_valid", "same content and parent")
    if comparison.get("content") != "different":
        return Decision("parked", "local commit comparison is incomplete")
    differences = comparison.get("differences", [])
    if any(item.get("path") is None for item in differences):
        return Decision("fresh_red_green_inventory", "parent changed")
    paths = {item["path"] for item in differences}
    if not paths <= set(test_files) | set(production_files):
        return Decision("parked", "change outside the approved scope")
    if paths & set(test_files):
        return Decision("fresh_red_green_inventory", "tests changed")
    return Decision("fresh_green_review", "production changed")


def reserve(directory):
    attempts = safe_path(directory, "attempts")
    attempts.mkdir(mode=0o700, exist_ok=True)
    for number in range(1, 100001):
        path = attempts / str(number)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return number, path
    raise Blocked("Verification attempt limit reached")


def copy_evidence(source, destination, evidence):
    require(bool(evidence), "No verification evidence manifest")
    for name, digest in sorted(evidence.items()):
        original = safe_path(source, name)
        require(original.is_file(), "Verification evidence is missing")
        raw = original.read_bytes()
        require(sha(raw) == digest, "Verification evidence differs")
        atomic_write(safe_path(destination, name), raw)


@dataclass(frozen=True, slots=True)
class ValidatedReuse:
    candidate: str
    parent: str
    policy: str
    evidence: tuple[tuple[str, str], ...]


def checked_files(flow, checkpoint, stage, candidate):
    records = flow.checked_quality_records(checkpoint)
    require(records and all(record.get("passed") is True and record.get("candidate") == candidate
                            and not record.get("missing") and not record.get("reason") for record in records),
            "No complete passing verification checkpoint")
    folder = records[0].get("evidence")
    require(isinstance(folder, str) and folder.startswith(stage + "-evidence-")
            and all(record.get("evidence") == folder for record in records), "Inconsistent verification checkpoint")
    directory = safe_path(flow.state.directory, folder)
    require(directory.is_dir(), "Verification evidence directory is missing")
    files = set()
    for path in directory.rglob("*"):
        require(not path.is_symlink(), "Linked verification evidence")
        if path.is_file():
            files.add(path.relative_to(flow.state.directory).as_posix())
    require(files and files == set(checkpoint["evidence"]), "Verification evidence manifest is incomplete")
    return records, checkpoint["evidence"]


def verify_reuse(flow, comparison):
    """Prove that the same-parent candidate has complete, current, reusable evidence."""
    data = flow.data
    require(comparison.get("content") == "match" and comparison.get("candidate") == flow.candidate_hash(),
            "Only an identical same-parent candidate can reuse all evidence")
    require(isinstance(flow.quality, Quality), "Reuse requires real verification evidence")
    require(identity(flow.root, flow.cfg) == data["baseline"], "The baseline checkout differs; fresh verification required")
    require(flow.policy_hash() == data["policy_hash"], "Policy changed; fresh verification required")
    require(flow.has_approval("baseline"), "The baseline approval is stale")
    if flow.planned():
        require(flow.has_approval("plan"), "The plan approval is stale")
    flow.require_approved_test_lines()
    flow.require_red_tests()
    candidate = flow.candidate_hash()
    require(data.get("verified_candidate") == candidate, "Candidate is not verified")
    parent = data["baseline"]["commit"]
    policy, options = data["policy_hash"], flow.cfg["quality"]
    runtime = flow.quality.runtime_identity(flow.root)
    accepted = data.get("red_tests") if flow.red_route() else None
    keys = [("green", candidate, json_sha(["green", parent, candidate, options, runtime, policy,
                                          *([accepted] if accepted else [])]))]
    if flow.red_route():
        require(accepted and data.get("red_test_text"), "No locked RED identity")
        red_candidate = json_sha({"baseline": data["baseline"]["fingerprint"], "edits": flow.tests_in_red()})
        keys.append(("red", red_candidate, json_sha(["red", parent, red_candidate, options, runtime, policy])))
    evidence = {}
    for stage, fingerprint, key in keys:
        checkpoint = data.get("quality_checkpoints", {}).get(key)
        require(checkpoint and checkpoint.get("policy_hash") == policy, "No current runtime and policy checkpoint")
        records, files = checked_files(flow, checkpoint, stage, fingerprint)
        evidence.update(files)
        if stage == "green":
            require(any(record.get("tests", 0) > 0 for record in records)
                    and all(not any(record.get(k, 0) for k in ("failures", "errors", "skipped"))
                            for record in records), "GREEN test outcomes are incomplete")
            require(any(record.get("baseline_inventory") for record in records), "No baseline test inventory")
            if accepted:
                require(any(record.get("negative_red") for record in records), "No negative RED control")
        else:
            require({json_sha(item) for record in records for item in record.get("red_tests", [])}
                    == {json_sha(item) for item in accepted}, "RED test identity changed")
    flow.quality_summary()
    review = data.get("final_review", {})
    require(review.get("binding") == flow.binding(diff=True) and review.get("verdict") == "APPROVED"
            and not blocking_findings(review), "Independent final review is not valid")
    flow.approval_value("final")  # includes independent security review where required
    require(flow.read_artifact(data["exported_diff"]) == flow.diff_text(), "Exported candidate diff is stale")
    artifacts = [review["artifact"], data["exported_diff"]]
    if flow.security_review():
        artifacts.append(data["security_final_review"]["artifact"])
    for artifact in artifacts:
        flow.read_artifact(artifact)
        evidence[artifact["path"]] = artifact["sha256"]
    require(flow.policy_hash() == policy and identity(flow.root, flow.cfg) == data["baseline"],
            "Policy or baseline changed during verification")
    return ValidatedReuse(candidate, parent, policy, tuple(sorted(evidence.items())))


def write_attempt(directory, *, state_bytes, comparison, decision, evidence=None, verified=None):
    """Reserve a fresh attempt; an interrupted attempt number is never reused.

    The original state.json is supplied as bytes and is never rewritten by this
    function. Reuse evidence must be checked before a result is marked VERIFIED.
    """
    if verified is not None:
        require(decision.route == "reuse_if_valid" and verified.candidate == comparison.get("candidate"),
                "Reuse proof does not match this attempt")
        evidence = dict(verified.evidence)
    require(decision.route != "reuse_if_valid" or bool(evidence), "Reuse requires checked evidence")
    number, path = reserve(directory)
    if evidence:
        copy_evidence(directory, path, evidence)
    # Route planning and artifact copying alone are not verification.
    result = {"attempt": number, "status": "VERIFIED" if verified is not None else "PARKED_HUMAN",
              "approval": "NOT_APPROVED",
              "source_state_sha256": sha(state_bytes), "comparison": comparison,
              "route": decision.route, "reason": decision.reason, "evidence": evidence or {}}
    if verified is not None:
        result.update(verified_candidate=verified.candidate, baseline_commit=verified.parent, policy_hash=verified.policy)
    require(not (path / "state.json").exists(), "Attempt state is already present")
    atomic_write(path / "state.json", json.dumps(result, indent=2, sort_keys=True).encode())
    return result


def comparison_decision(root, data, prefix):
    result = compare(root, data, prefix)
    scope = data.get("refinement", {})
    return result, decide(result, scope.get("test_files", ()), scope.get("implementation_files", ()))


def production_attempt(flow, comparison, state_bytes, make_flow):
    """Verify a same-parent manual production edit; never run a correction writer."""
    data = flow.data
    # A manual amend can preserve the candidate trailer while changing its content.
    # Find an exact local historical commit; a message alone is never evidence.
    history = commit.text(flow.root, "log", "--all", "--max-count=100", "--format=%H",
                          "--fixed-strings", f"--grep={commit.trailer(flow.candidate_hash())}", local_only=True)
    original = next((item for sha in history.splitlines()
                     if (item := compare(flow.root, data, sha))["content"] == "match"), None)
    require(original is not None, "An exact committed historical candidate is required for production-only reuse")
    proof = verify_reuse(flow, original)
    edits = dict(data["edits"])
    differences = comparison["differences"]
    require(differences and all(item["path"] in flow.task["implementation_files"]
                                and item["reason"] == "file content differs" for item in differences),
            "Production-only reverify requires unchanged paths and executable modes")
    new_tree = commit.tree(flow.root, comparison["commit"], local_only=True)
    blobs = commit.contents(flow.root, [new_tree[item["path"]][1] for item in differences], local_only=True)
    for item in differences:
        name = item["path"]
        text = blobs[new_tree[name][1]].decode("utf-8")
        require(redact(text) == text, "Credential-shaped candidate edit")
        edits[name] = text
    number, path = reserve(flow.state.directory)
    # Copy immutable evidence and artifact files without importing or executing candidate code.
    for source in flow.state.directory.rglob("*"):
        relative = source.relative_to(flow.state.directory)
        if relative.parts[0] in {"attempts", "state.json", "lock"}:
            continue
        require(not source.is_symlink(), "Linked historical evidence")
        if source.is_file():
            atomic_write(safe_path(path, relative.as_posix()), source.read_bytes())
    for name, digest in proof.evidence:
        require(sha(safe_path(path, name).read_bytes()) == digest, "Historical evidence changed during copy")
    fresh = deepcopy(data)
    fresh["edits"] = edits
    fresh["stage"] = "GREEN_VERIFICATION"
    fresh["attempt"] = number
    fresh["attempt_status"] = "RUNNING"
    fresh["approval"] = "NOT_APPROVED"
    fresh["source_state_sha256"] = sha(state_bytes)
    fresh["intervention"] = "hand_edit"
    fresh["approvals"].pop("final", None)
    for key in ("verified_candidate", "exported_diff", "final_review", "security_final_review", "resume_stage",
                "correction_reason", "green_correction", "auto_recheck", "correction_history"):
        fresh.pop(key, None)
    atomic_write(path / "state.json", json.dumps(fresh, indent=2, sort_keys=True).encode())
    new = make_flow(State(path, flow.task))
    status, reason = "PARKED_HUMAN", "New candidate did not pass GREEN and independent review"
    try:
        new.prepare()
        new.implement("GREEN_VERIFICATION")
        if new.data["stage"] == "FINAL_REVIEW":
            require(compare(new.root, new.data, comparison["commit"])["content"] == "match",
                    "GREEN changed the supplied commit; fresh verification required")
            new.prepare()
            new.implement("FINAL_REVIEW")
        if new.data["stage"] == "FINAL_APPROVAL_REQUIRED":
            require(compare(new.root, new.data, comparison["commit"])["content"] == "match",
                    "Reviewed candidate differs from the supplied commit")
            status, reason = "VERIFIED", "New GREEN and independent final review; human approval required"
    except VerrunError as error:
        reason = str(error)
    new.data.update(attempt_status=status, approval="NOT_APPROVED", attempt_reason=reason)
    new.state.save()
    return {"attempt": number, "status": status, "approval": "NOT_APPROVED", "reason": reason,
            "route": "fresh_green_review", "source_state_sha256": sha(state_bytes),
            "comparison": comparison, "verified_candidate": new.data.get("verified_candidate") if status == "VERIFIED" else None}


def fresh_candidate(flow, comparison):
    """Resolve the exact changes against the supplied commit's actual parent, not the historical parent."""
    require(not flow.planned() and flow.red_route() and not flow.test_updates() and not flow.cfg["quality"].get("derived"),
            "Fresh verification needs re-refinement for planned, GREEN-only, exact test-update or derived routes")
    require(flow.data.get("policy_hash") == flow.policy_hash(), "Policy changed; refine again before fresh verification")
    candidate = comparison["commit"]
    parent_line = commit.text(flow.root, "rev-list", "--parents", "-1", candidate, local_only=True).split()
    require(len(parent_line) == 2 and parent_line[0] == candidate, "Candidate must have exactly one parent")
    parent = parent_line[1]
    baseline = identity(flow.root, flow.cfg)
    require(baseline["commit"] == parent, "Check out the supplied candidate's parent before fresh verification")
    require(flow.refinement_current(baseline, sha(flow.spec_path.read_bytes())),
            "Refinement inputs changed; a fresh refinement is required")
    require(not (problem := flow.scope_problem()), problem or "Invalid scope")
    before = commit.tree(flow.root, parent, local_only=True)
    after = commit.tree(flow.root, candidate, local_only=True)
    manifest = baseline["manifest"]
    require(not baseline["untracked"] and not commit.manifest_differences(flow.root, before, manifest, local_only=True)
            and all(name in manifest for name in before if selected(flow.cfg, name)),
            "Source checkout does not match the committed parent")
    changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    require(changed and set(changed) <= set(flow.task["test_files"]) | set(flow.task["implementation_files"]),
            "Candidate changes files outside the approved scope")
    require(all(name in after and after[name][0] == (before[name][0] if name in before else "100644")
                and after[name][0] in {"100644", "100755"} for name in changed),
            "Fresh verification requires regular files and unchanged executable modes, with no deletions")
    blobs = commit.contents(flow.root, [after[name][1] for name in changed], local_only=True)
    edits = {name: blobs[after[name][1]].decode("utf-8") for name in changed}
    require(all(redact(text) == text and "\0" not in text for text in edits.values()), "Unsafe candidate content")
    require(set(edits) & set(flow.task["test_files"]), "Fresh verification requires a changed test relative to the parent")
    return baseline, edits


def fresh_attempt(flow, comparison, state_bytes, make_flow, confirm):
    """Fresh human-bound RED/GREEN/inventory and review; never reuse previous approvals or call a writer."""
    baseline, edits = fresh_candidate(flow, comparison)
    number, path = reserve(flow.state.directory)
    # Start a genuinely empty workflow. Keep only the refinement whose inputs and policy still match.
    state = State(path, deepcopy(flow.task), flow.pipeline)
    state.data.update(stage="REFINED", refinement=deepcopy(flow.data["refinement"]), attempt=number,
                      attempt_status="RUNNING", approval="NOT_APPROVED", source_state_sha256=sha(state_bytes),
                      intervention="hand_edit")
    state.save()
    new = make_flow(state)
    status, reason = "PARKED_HUMAN", "Fresh verification did not pass all gates and review"
    try:
        new.prepare()
        require(new.data["baseline"] == baseline and new.data["policy_hash"] == flow.data["policy_hash"]
                and new.data["task_hash"] == flow.data["task_hash"], "Verification subject changed")
        # Validate the manual proposal with the same test-line and content rules as a writer's proposal.
        tests = {name: content for name, content in edits.items() if name in new.task["test_files"]}
        production = {name: content for name, content in edits.items() if name not in tests}
        new.apply({"changes": [{"path": name, "content": text} for name, text in tests.items()]}, tests=True)
        if production:
            new.apply({"changes": [{"path": name, "content": text} for name, text in production.items()]}, tests=False)
        expected = new.candidate_hash()
        require(compare(new.root, new.data, comparison["commit"])["content"] == "match",
                "Candidate differs from the supplied commit")
        diff = new.diff_text()
        require(redact(diff) == diff, "Cannot safely display the candidate diff")

        def approve_candidate(label, binding):
            subject = {**binding, "candidate_commit": comparison["commit"], "candidate_hash": expected,
                       "diff_sha256": sha(diff.encode())}
            accepted = confirm("fresh verification baseline and candidate", subject, diff)
            if accepted:
                require(new.candidate_hash() == expected and new.diff_text() == diff,
                        "Candidate changed during confirmation")
                new.data["reverify_binding"] = {"binding": subject, "at": now()}
            return accepted

        require(new.approve("baseline", approve_candidate), "Fresh human approval declined; no checks or models started")
        # No model call is granted with the approval; normal extra-call consent governs review(s).
        new.grant([])
        new.write_context()
        new.state.move("TEST_IMPLEMENTATION", "Human approved exact manual candidate for fresh verification")
        new.data["edits"] = tests
        new.data["set_aside"] = production
        new.state.move("RED_VERIFICATION", "Fresh tests only; production changes set aside")
        new.prepare()
        new.implement("RED_VERIFICATION")
        require(new.data["stage"] == "GREEN_VERIFICATION", "Fresh RED did not demonstrate the required assertion failure")
        require(new.candidate_hash() == expected and new.has_approval("baseline"), "Fresh RED changed the approved candidate")
        new.prepare()
        new.implement("GREEN_VERIFICATION")
        require(new.data["stage"] == "FINAL_REVIEW", "Fresh GREEN did not pass")
        require(new.candidate_hash() == expected and compare(new.root, new.data, comparison["commit"])["content"] == "match",
                "Fresh GREEN changed the approved commit")
        new.prepare()
        new.implement("FINAL_REVIEW")
        require(new.data["stage"] == "FINAL_APPROVAL_REQUIRED" and new.candidate_hash() == expected,
                "Fresh independent final review did not approve the exact candidate")
        new.prepare()
        require(new.data.get("verified_candidate") == expected, "Fresh candidate is not verified")
        verify_reuse(new, compare(new.root, new.data, comparison["commit"]))
        status, reason = "VERIFIED", "Fresh RED, GREEN, inventory and independent review; final approval required"
    except (VerrunError, UnicodeError) as error:
        reason = str(error)
    new.data.update(attempt_status=status, approval="NOT_APPROVED", attempt_reason=reason)
    new.state.save()
    return {"attempt": number, "status": status, "approval": "NOT_APPROVED", "reason": reason,
            "route": "fresh_red_green_inventory", "source_state_sha256": sha(state_bytes), "comparison": comparison,
            "verified_candidate": new.data.get("verified_candidate") if status == "VERIFIED" else None}
