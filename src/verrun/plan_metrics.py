"""Observed plan revisions, grants and historical calls from saved state. No scoring or workflow decisions."""
from collections import Counter

STAGES = ("plan", "review", "consolidate", "rereview")
OUTCOMES = ("zero_revisions", "revised", "changes_required", "no_plan", "cancelled_before_plan",
            "unsettled", "unknown")
RESET = ("BACKLOG", "REFINING", "REFINED")
PLANNING = ("PLANNING", "PLAN_READY", "PLAN_REVIEW", "CHANGES_REQUIRED", "PLAN_APPROVAL_REQUIRED")
WORK = (*PLANNING, "TEST_IMPLEMENTATION", "RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION",
        "FINAL_REVIEW", "FINAL_APPROVAL_REQUIRED", "COMPLETED")


def _count(value):
    return type(value) is int and 0 <= value < 2**63


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _budget(raw):
    """Only aggregate well-formed grants. Older states may have no grant at all."""
    if not isinstance(raw, dict) or not _count(raw.get("extra")):
        return None
    for key in ("planned", "started"):
        counts = raw.get(key)
        if not isinstance(counts, dict) or not all(_count(v) for v in counts.values()):
            return None
    return raw


def _initial_scope(data):
    """First approval on the current baseline, before later scope extensions."""
    history = data.get("scope_extensions", [])
    if not isinstance(history, list):
        return None
    approvals = _mapping(history[0]).get("previous") if history else data.get("approvals")
    baseline = _mapping(_mapping(approvals).get("baseline"))
    binding = _mapping(baseline.get("binding"))
    scope = _mapping(binding.get("scope"))
    base = _mapping(data.get("baseline"))
    if ("extensions" in scope or binding.get("pipeline") != data.get("pipeline")
            or ("commit" in base and base["commit"] != binding.get("baseline_commit"))
            or ("fingerprint" in base and base["fingerprint"] != binding.get("source_fingerprint"))
            or not all(isinstance(scope.get(key), list) for key in ("test_files", "implementation_files"))):
        return None
    return scope


def _outcome(data, revisions, budget, active):
    # A revision is counted when the new plan exists, even if its review later stops or is cancelled.
    if revisions:
        return "revised"
    stage = data.get("stage")
    plan_ready = ("PLAN_APPROVAL_REQUIRED" in active
                  or isinstance(_mapping(data.get("approvals")).get("plan"), dict))
    if not plan_ready and active.isdisjoint(PLANNING):
        planned = budget["planned"] if budget else {}
        if (planned.get("implement") and not planned.get("plan")) or (
                data.get("pipeline") == "fast" and not planned.get("plan")):
            return "no_plan"
    if revisions is None:
        return "unknown"
    if plan_ready:
        started = budget["started"] if budget else {}
        if started.get("consolidate") or started.get("rereview") or "CHANGES_REQUIRED" in active:
            return "unknown"
        return "zero_revisions"
    if "CHANGES_REQUIRED" in active:
        return "changes_required"
    if stage == "CANCELLED":
        return "cancelled_before_plan"
    return "unsettled" if stage in (*RESET, *PLANNING, "BLOCKED", "PAUSED", "FAILED") else "unknown"


def task_record(data, scope_band):
    """Reduce one saved task without retaining paths, messages or provider answers."""
    active, reset, resumed = set(), False, False
    for event in data.get("events", ()):
        source, target = event.get("from"), event.get("to")
        if target in RESET:
            reset |= bool(active)
            active.clear()
        elif target in WORK:
            active.add(target)
            resumed |= source in ("BLOCKED", "PAUSED", "FAILED")
    if data.get("stage") in WORK:
        active.add(data["stage"])
    base = _mapping(data.get("baseline"))
    history, reviewers, previous, unfinished = Counter(), set(), 0, 0
    for run in data.get("runs", ()):
        stage = run.get("stage")
        if stage not in STAGES:
            continue
        history[stage] += 1
        unfinished += run.get("unfinished") is True
        binding = _mapping(run.get("binding"))
        if any(isinstance(old, str) and isinstance(new, str) and old and new and old != new
               for old, new in ((binding.get("baseline_commit"), base.get("commit")),
                                (binding.get("source_fingerprint"), base.get("fingerprint")))):
            previous += 1
        elif stage in ("review", "rereview") and isinstance(run.get("role"), str) and run["role"]:
            reviewers.add(run["role"])
    raw = data.get("model_calls")
    budget = _budget(raw)
    value = data.get("plan_revisions")
    revisions = value if _count(value) else None
    return {"outcome": _outcome(data, revisions, budget, active), "rounds": revisions,
            "scope": scope_band({"refinement": _initial_scope(data)}),
            "budget": budget, "malformed": raw is not None and budget is None,
            "runs": history, "previous": previous, "unfinished": unfinished, "multi_reviewer": len(reviewers) > 1,
            "new_baseline": reset, "resumed": resumed, "cancelled": data.get("stage") == "CANCELLED"}


def _calls(rows):
    counts = dict.fromkeys(STAGES, 0)
    for row in rows:
        for stage in STAGES:
            counts[stage] += row.get(stage, 0)
    return {**counts, "initial_total": counts["plan"] + counts["review"],
            "revision_total": counts["consolidate"] + counts["rereview"]}


def summarize(records):
    """One task per selected state. Approval slots cover all stages, starts and runs count calls."""
    outcomes = Counter(record["outcome"] for record in records)
    budgets = [r["budget"] for r in records if r["budget"] is not None]
    malformed = sum(r["malformed"] for r in records)
    observed = Counter((r["scope"], r["outcome"]) for r in records
                       if r["outcome"] in ("revised", "zero_revisions"))
    return {
        "tasks_total": len(records),
        "outcomes": {name: outcomes[name] for name in OUTCOMES},
        "lifecycle": {name: sum(r[name] for r in records) for name in ("new_baseline", "resumed", "cancelled")},
        "revisions": {"tasks_revised": outcomes["revised"], "rounds": sum(r["rounds"] or 0 for r in records),
                      "multi_reviewer_tasks": sum(r["multi_reviewer"] for r in records)},
        "by_initial_scope": {band: {"revised": observed[band, "revised"],
                                     "zero_revisions": observed[band, "zero_revisions"]}
                             for band in ("1-3", "4-6", "7+")},
        "scope_not_recorded": observed[None, "revised"] + observed[None, "zero_revisions"],
        "budgets": {"count": len(budgets), "malformed": malformed,
                    "missing": len(records) - len(budgets) - malformed,
                    "approved_extra_slots": sum(b["extra"] for b in budgets),
                    "planned": _calls(b["planned"] for b in budgets),
                    "started": _calls(b["started"] for b in budgets)},
        "historical_runs": {**_calls(r["runs"] for r in records),
                            "unfinished_plan_runs": sum(r["unfinished"] for r in records),
                            "prior_baseline_plan_runs": sum(r["previous"] for r in records)},
    }


def summary_lines(rounds):
    out, budget = rounds["outcomes"], rounds["budgets"]
    calls, runs = budget["started"], rounds["historical_runs"]
    return [
        f"Plan rounds: revised {out['revised']} ({rounds['revisions']['rounds']} rounds) · "
        f"first pass {out['zero_revisions']} · no plan {out['no_plan']} · "
        f"unresolved {out['unsettled'] + out['changes_required'] + out['cancelled_before_plan']} · unknown {out['unknown']}",
        f"Plan calls: budget starts {calls['initial_total']} initial, {calls['revision_total']} revision "
        f"({budget['count']} budgets) · saved runs {runs['initial_total']} initial, {runs['revision_total']} revision",
        f"Extra slots across all stages: {budget['approved_extra_slots']} · "
        f"budgets missing {budget['missing']}, malformed {budget['malformed']}",
    ]
