"""Read the checks of one task from saved decisions. These labels never authorize a transition."""
from ..kernel import Blocked, json_sha, sha
from ..kernel.errors import VerrunError
from . import approval_points, receipt, strictness
from .candidate import OWNER, candidate_digest


def skipped_review(approval):
    binding = approval.get("binding", {})
    return (approval.get("actor") == OWNER and binding.get("final_review_skipped") is True
            and "final_review" not in binding and "security_review" not in binding)


def _approved(review, digest, binding):
    return bool(digest and review.get("verdict") == "APPROVED" and review.get("binding") == binding
                and review.get("artifact", {}).get("sha256") == digest)


def _review(data, final, binding):
    if skipped_review(data["approvals"]["final"]) and not data.get("final_review"):
        return "none"
    if not _approved(data.get("final_review", {}), final.get("final_review"), binding):
        return receipt.UNKNOWN
    reviewers = ["code_reviewer"]
    if "security_review" in final:
        if not _approved(data.get("security_final_review", {}), final["security_review"],
                         {**binding, "stage": "final-review"}):
            return receipt.UNKNOWN
        reviewers.append("security_reviewer")
    # Only pipelines enforcing provider separation record accepted providers. Role assignments
    # in today's configuration would say nothing about who actually wrote or reviewed this patch.
    history = data.get("role_providers", {})
    writers = {p for role in ("developer", "documentation", "test_writer", "planner", "orchestrator")
               for p in history.get(role, ())}
    if (final.get("review_independence") == "provider" and
            (history.get("developer") or history.get("documentation")) and
            all(history.get(role) and writers.isdisjoint(history[role]) for role in reviewers)):
        return "cross-provider"
    return "same-provider"


def _red(data, green):
    """Match a negative control on this GREEN, or RED on precisely the locked test text."""
    accepted = data.get("red_tests")
    locked = data.get("red_test_text")
    if not locked:
        return False
    for row in green:
        control = row.get("negative_red", {})
        records = control.get("records", [])
        if (accepted and records and all(r.get("passed") is True for r in records)
                and {json_sha(t) for r in records for t in r.get("red_tests", [])}
                == {json_sha(t) for t in accepted}):
            return True
    tests = {path: data["edits"][path] for path in locked if path in data["edits"]}
    if {path: sha(text.encode()) for path, text in tests.items()} != locked:
        return False
    digest = candidate_digest({**data, "edits": tests, "derived": {}})
    return any(row.get("candidate") == digest and row.get("passed") is True
               and row.get("evidence", "").startswith("red-evidence-")
               and (row.get("gate") == "RED" or row.get("gate", "").endswith("-RED"))
               for row in data.get("gates", []))


def _checks(data, green, mode):
    # A previous passing batch cannot speak for a later failed run on the same candidate.
    latest = next((r for r in reversed(data.get("gates", []))
                   if r.get("candidate") == data.get("verified_candidate")
                   and str(r.get("evidence")).startswith("green-evidence-")), None)
    if (not green or (latest and latest["evidence"] != green[0]["evidence"])
            or any(r.get("missing") or r.get("reason") or r.get("failures") or r.get("errors") for r in green)):
        return {}
    ran = {"verification": "green"}
    # Diff checks and integration coverage are not test reports. An absent count is unknown.
    reports = [r for r in green if "tests" in r or "skipped" in r or r.get("reports")]
    if reports and all(type(r.get("skipped")) is int and r["skipped"] >= 0 for r in reports):
        ran["skipped_tests"] = sum(r["skipped"] for r in reports)
    if mode == "red" and _red(data, green):
        ran["verification"] = "red"
    if mode == "preserve":
        inventories = [r["baseline_inventory"] for r in green if "baseline_inventory" in r]
        if (len(inventories) == 1 and inventories[0].get("reduced") == []
                and isinstance(inventories[0].get("added"), dict)
                and any(r.get("tests", 0) > 0 for r in reports) and ran.get("skipped_tests") == 0):
            ran["verification"] = "preserve"
    return ran


def _observed(data, green_records, read_artifact):
    approvals = data.get("approvals", {})
    base = data.get("baseline", {})
    origin = {"baseline_commit": base.get("commit"), "source_fingerprint": base.get("fingerprint")}
    common = {**origin, "policy_hash": data.get("policy_hash"), "task_hash": data.get("task_hash")}
    actors = {}
    ran = {"approvals": actors}

    def current(kind, **extra):
        saved = approvals.get(kind, {})
        bound = saved.get("binding", {})
        if all(common.values()) and all(bound.get(k) == v for k, v in {**common, **extra}.items()):
            actors[kind] = saved.get("actor")
            return bound
        return {}

    scope = current("baseline").get("scope")
    if not scope:
        return ran
    ran.update(files=len(set(scope["test_files"] + scope["implementation_files"] + scope.get("delete_files", []))),
               test_updates=len(scope.get("test_updates", [])))
    plan_hash = data.get("plan", {}).get("sha256")
    binding = {**origin, "task_id": data["task_id"], "plan_hash": plan_hash}
    plan = current("plan", scope=scope, plan_hash=plan_hash) if plan_hash else {}
    if plan:
        stage = data.get("plan_review_round", "rereview")
        decisions = data.get("reviews", {}).get(stage, {})
        ran.update(plan=True, plan_reviews=sum(
            _approved(decisions.get(role, {}), plan.get("re_reviews", {}).get(role),
                      {**binding, "stage": stage, "diff_hash": None})
            for role in ("architect", "tester")))
    elif not plan_hash and "plan" not in approvals:
        ran["plan"] = False
    if data.get("stage") != "COMPLETED":
        return ran
    candidate = candidate_digest(data)
    if data.get("verified_candidate") != candidate:
        return ran
    final = current("final", scope=scope, plan_hash=plan_hash, tested=candidate, diff_hash=candidate)
    if final:
        ran.update(_checks(data, green_records(data, candidate), scope["verification"]))
        ran["review"] = _review(data, final, {**binding, "diff_hash": candidate})
        entry = final.get("changelog_entry")
        if type(entry) is bool:
            # Status and SUMMARY can be read without checking the delivery first.
            if read_artifact is not None:
                exported = data["exported_diff"]
                if (final.get("exported_diff") != exported["sha256"] or
                        approval_points.changelog_entry(read_artifact(exported)) is not entry):
                    return {}
            ran["changelog"] = entry
    return ran


def label(data, green_records, cfg=None, *, read_artifact=None):
    """An archived approval outranks both mutable task settings and the current checkout.
    Never apply today's profile retroactively to an approved task with no profile.
    """
    approvals = data.get("approvals") or {}
    sources = [approvals.get(k, {}).get("binding") or {} for k in ("final", "baseline")]
    sources.append(data)
    if "baseline" not in approvals and data.get("stage") != "COMPLETED":
        sources.append(cfg or {})
    table = next((s["strictness"] for s in sources if "strictness" in s), None)
    if table is None:
        return None
    try:
        gates = strictness.resolve(table)
    except Blocked:
        return None
    try:
        ran = _observed(data, green_records, read_artifact)
    except (AttributeError, KeyError, TypeError, ValueError, OSError, VerrunError):
        ran = {}
    required = next((s["required_approvals"] for s in sources if "required_approvals" in s), ())
    if not isinstance(required, (tuple, list)) or any(v not in ("scope", "plan", "final") for v in required):
        return receipt.stamp(gates, {})
    return receipt.stamp(gates, ran, required=required)
