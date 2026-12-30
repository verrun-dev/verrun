"""Which task is next, and why it may still be unable to run.

The queue sees only plain facts. It never inspects a checkout, runs a clock, opens a terminal
or asks a provider. A blocked first choice is reported to the operator and is never skipped.
"""
from dataclasses import dataclass

from ..kernel import INTERRUPTED
from ..stop_notes import exhausted, stop_reason


CLOSED = frozenset({"CANCELLED", "COMPLETED"})


def select_pending(
    tasks: dict,
    stages: dict[str, str],
    *,
    priority: str | None = None,
) -> tuple[list[tuple[str, dict]], set[str]]:
    """Return `(pending_pairs, completed_ids)` using `run-all`'s exact filter and `(priority, id)` sort."""
    ordered = sorted(
        (
            (key, task)
            for key, task in tasks.items()
            if not priority or task.get("priority", "P2") == priority
        ),
        key=lambda pair: (pair[1].get("priority", "P2"), pair[0]),
    )
    completed = {key for key, stage in stages.items() if stage == "COMPLETED"}
    pending = [(key, task) for key, task in ordered if stages.get(key) not in CLOSED]
    return pending, completed


def first_eligible(
    pending: list[tuple[str, dict]],
    completed: set[str],
) -> tuple[str, dict] | None:
    """Select the first open task in priority order whose `dependencies` are all `COMPLETED`."""
    return next(
        ((key, task) for key, task in pending if set(task.get("dependencies") or ()) <= completed),
        None,
    )


@dataclass(frozen=True)
class Step:
    """One live queue decision. An isolation stop names a task even if none is eligible."""
    action: str
    entry: tuple[str, dict] | None = None

    def after_stage(self, stage: str) -> "Step":
        """Resolve an isolated choice with the selected task's fresh stage, without selecting again."""
        if self.action != "check_stage":
            raise ValueError("Only an isolated task awaiting its stage can be checked")
        return Step("interrupted_stage" if stage in INTERRUPTED else "resume", self.entry)


def next_step(
    pending: list[tuple[str, dict]],
    completed: set[str],
    *,
    isolated: bool,
    unattended_available: bool,
) -> Step:
    """Choose from select_pending's order without consuming a task or marking it complete.

    The isolation check takes precedence over unmet dependencies for any nonempty batch.
    Only check_stage asks the caller to read the task again before dispatch.
    """
    if not pending:
        return Step("empty")
    first = first_eligible(pending, completed)
    if not unattended_available:
        return Step("isolation_required", first or pending[0])
    if first is None:
        return Step("unmet_dependencies")
    return Step("check_stage" if isolated else "run", first)


def dependency_cycles(tasks: dict, closed_ids: set[str]) -> set[str]:
    """Open tasks on, or waiting for, a cycle. Remove tasks that wait on no other open task first."""
    open_ids = tasks.keys() - closed_ids
    waiting = {key: open_ids.intersection(tasks[key].get("dependencies") or ()) for key in open_ids}
    dependents = {key: [] for key in open_ids}
    for key, edges in waiting.items():
        for other in edges:
            dependents[other].append(key)
    ready = [key for key, edges in waiting.items() if not edges]
    while ready:
        done = ready.pop()
        for key in dependents[done]:
            waiting[key].remove(done)
            if not waiting[key]:
                ready.append(key)
    return {key for key, edges in waiting.items() if edges}


def blocking_dependencies(key, dependencies, stages, pending_ids, cyclic_ids):
    """Give each unmet dependency its reason, in the order the owner registered it."""
    result = []
    for dep in dependencies:
        stage = stages.get(dep)
        if stage == "COMPLETED":
            continue
        if dep not in stages:
            reason = "missing"
        elif stage == "CANCELLED":
            reason = "cancelled"
        elif key in cyclic_ids and dep in cyclic_ids:
            reason = "cycle"
        elif dep not in pending_ids:
            reason = "filtered_out"
        else:
            reason = "pending"
        result.append({"id": dep, "reason": reason, "stage": stage})
    return result


def queue_status(pending, first_id, first_blockers, cyclic_ids):
    """Queue status and the reasons the first choice cannot run, if any."""
    if not pending:
        return "empty", []
    if first_id is not None:
        return "eligible", first_blockers
    if any(key in cyclic_ids for key, _ in pending):
        return "dependency_cycle", ["dependency_cycle"]
    return "blocked_dependencies", ["unmet_dependencies"]


@dataclass(frozen=True)
class Batch:
    """One command and its checkout-wide quota snapshot, shared by every task in the preview."""
    isolated: bool
    unattended_available: bool
    host_jdk: bool
    pipeline: str | None
    subscription: bool
    claude: bool
    quota: dict
    now_epoch: int
    unsupported_build: bool = False


@dataclass(frozen=True)
class Observations:
    """Facts read from the task's checkout. None for the source means its identity is unknown."""
    source: dict | None
    spec_changed: bool
    active: bool
    unknown_outcome: bool
    delivery_ready: bool | None


def role_blockers(batch, next_roles, assignments):
    """Check consent for every required role. Only the upcoming calls need quota now."""
    result = []
    for role, provider in assignments.items():
        reasons = []
        if provider is None:
            reasons.append("model_assignment_unknown")
        else:
            if role in next_roles and exhausted(batch.quota.get(provider), batch.now_epoch):
                reasons.append("provider_quota_exhausted")
            if provider == "claude" and not batch.claude:
                reasons.append("claude_authorization_required")
            if provider != "local" and not batch.subscription:
                reasons.append("subscription_consent_required")
        if reasons:
            result.append({"role": role, "reasons": reasons})
    return result


def execution_blockers(batch, observed, data, *, in_cycle, blocking_deps, missing_sources,
                       next_roles, blocked_roles, stale_security, approval_blocker):
    """Combine ordered reasons without granting consent or changing task selection."""
    blockers = []
    if in_cycle:
        blockers.append("dependency_cycle")
    elif blocking_deps:
        blockers.append("unmet_dependencies")
    for issue in missing_sources:
        if issue["reason"] in {"source_unknown", "evidence_unavailable"}:
            blockers.append("source_prerequisite_unverified")
        else:
            blockers.append("missing_required_source")
    if not batch.isolated:
        blockers.append("isolation_flag_required")
    elif not batch.unattended_available:
        blockers.append("os_sandbox_unavailable")
    if batch.isolated and batch.unsupported_build:
        blockers.append("isolated_build_unsupported")
    elif batch.isolated and batch.host_jdk:
        blockers.append("isolated_host_jdk_unsupported")

    if observed.active:
        blockers.append("active_run")
    if observed.unknown_outcome:
        blockers.append("unknown_outcome_m6")
    stage = data["stage"]
    if stage in INTERRUPTED:
        blockers.append("interrupted_stage")
        events = data.get("events") or []
        if stage == "BLOCKED" and events and isinstance(events[-1], dict) and stop_reason(events[-1]) == "quota":
            blockers.append("provider_quota_exhausted")

    if batch.pipeline and data.get("pipeline") and data["pipeline"] != batch.pipeline:
        blockers.append("pipeline_pinned")
    for role in blocked_roles:
        blockers.extend(role["reasons"])
    if not batch.subscription and not next_roles:
        blockers.append("subscription_consent_required")
    if stale_security:
        blockers.append("security_review_stale")

    if data.get("stale"):
        blockers.append("baseline_drift")
    elif isinstance(data.get("baseline"), dict):
        if observed.source is None:
            blockers.append("source_prerequisite_unverified")
        elif observed.source != data["baseline"] or observed.spec_changed:
            blockers.append("baseline_drift")
    if data.get("pending_scope"):
        blockers.append("scope_extension_requires_owner")
    if "baseline" in data.get("approvals", {}) and data.get("model_calls") is None:
        blockers.append("legacy_uncounted_approval")
    if approval_blocker:
        blockers.append(approval_blocker)
    if observed.delivery_ready is None:
        blockers.append("delivery_unknown")
    elif not observed.delivery_ready:
        blockers.append("delivery_not_ready")
    return list(dict.fromkeys(blockers))
