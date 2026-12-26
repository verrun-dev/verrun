"""Batch queue filtering, priority ordering, first-task selection, and read-only JSON preview.

Shared between `verrun run-all` execution and `verrun run-all --dry-run --json` so both evaluate
the exact same candidate order and dependency eligibility rule.

Queue eligibility (`dependencies <= completed`) is strictly separated from execution readiness:
missing `requires_source` checkout integration, provider quota cooldowns (hvilemodus), M6
interrupted model calls with unknown outcome, pending owner decisions/consents, baseline drift,
and unclarified OS isolation never appear as `execution_ready: true`.

Inspection is 100% read-only: no builds are started, no OS sandboxes are instantiated, no locks
are taken, and no state files are created or modified.
"""
from collections.abc import Callable
import hashlib
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

from .. import call_budget, delivery, metrics
from ..core import INTERRUPTED, TRANSITIONS, VerrunError, assigned_role, identity, profile, safe_path, sha
from ..provider_contract import valid_model
from ..rules import Rules
from ..source_requirements import new_notes
from ..stop_notes import exhausted, stop_reason
from ..task_views import stop_decisions
from ..timing import read_timing
from ..workflow_steps import model_roles
from .approval_rules import PERSON_RISKS, untested_production
from .automatic_run import SCOPE_LIMIT_FILES, permissions

SCHEMA_VERSION = 1
CLOSED = frozenset({"CANCELLED", "COMPLETED"})
KNOWN_STAGES = frozenset(TRANSITIONS) | INTERRUPTED
STATE_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, VerrunError)

ORDERING_NOTE = (
    "Only first_eligible_id is selected now. Any subsequent order is conditional on preceding "
    "tasks completing and any required source changes being integrated."
)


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


def preview_lines(
    pending: list[tuple[str, dict]],
    stages: dict[str, str],
    completed: set[str],
) -> list[str]:
    """Format legacy `verrun run-all --dry-run` lines without altering historical wording."""
    lines = []
    for key, task in pending:
        stage = stages[key]
        waiting = set(task.get("dependencies") or ()) - completed
        sources = task.get("requires_source") or []
        lines.append(
            f"[VERRUN] Batch preview · {key} · {stage}"
            + (f" · waiting for {', '.join(sorted(waiting))}" if waiting else "")
            + (f" · requires source from {', '.join(sources)}" if sources else "")
        )
    return lines


def dependency_cycles(tasks: dict, closed_ids: set[str]) -> set[str]:
    """Return IDs of open tasks that participate in or depend on a dependency cycle."""
    open_ids = {key for key in tasks if key not in closed_ids}
    state: dict[str, int] = {}  # 1 = visiting, 2 = done
    cyclic: set[str] = set()

    def visit(node: str, stack: list[str]) -> bool:
        mark = state.get(node, 0)
        if mark == 1:
            if node in stack:
                cyclic.update(stack[stack.index(node):])
            else:
                cyclic.add(node)
            return True
        if mark == 2:
            return node in cyclic
        state[node] = 1
        stack.append(node)
        hits_cycle = False
        for dep in tasks[node].get("dependencies") or ():
            if dep in open_ids and visit(dep, stack):
                hits_cycle = True
        stack.pop()
        state[node] = 2
        if hits_cycle:
            cyclic.add(node)
        return hits_cycle

    for task_id in sorted(open_ids):
        if state.get(task_id, 0) == 0:
            visit(task_id, [])
    return cyclic


def _manifest_fingerprint(manifest: dict) -> str:
    digest = hashlib.sha256()
    for name in sorted(manifest, key=os.fsencode):
        entry = manifest[name]
        digest.update(
            os.fsencode(name)
            + b"\0"
            + entry["kind"].encode()
            + bytes.fromhex(entry["sha256"])
        )
    return digest.hexdigest()


def _differing_edits(edits: dict, manifest: dict) -> list[str]:
    return sorted(
        name
        for name, content in edits.items()
        if manifest.get(name, {}).get("kind", "M") == "M"
        or hashlib.sha256(content.encode()).hexdigest() != manifest[name]["sha256"]
    )


def _check_source_prerequisite(
    root: Path,
    local: Path,
    tasks: dict,
    req_id: str,
    states: dict[str, dict],
    current_manifest: dict | None,
) -> dict | None:
    """Read-only check of one `requires_source` prerequisite against the current checkout manifest."""
    if req_id not in tasks:
        return {"id": req_id, "reason": "missing_task"}
    prior_data = states.get(req_id)
    if not isinstance(prior_data, dict):
        return {"id": req_id, "reason": "evidence_unavailable"}
    if prior_data.get("stage") != "COMPLETED":
        return {"id": req_id, "reason": "incomplete_task"}
    if current_manifest is None:
        return {"id": req_id, "reason": "source_unknown"}

    try:
        edits = prior_data.get("edits")
        base = prior_data.get("baseline")
        before = base.get("manifest") if isinstance(base, dict) else None
        verified = prior_data.get("verified_candidate")
        final_review = prior_data.get("final_review")
        final_app = (prior_data.get("approvals") or {}).get("final")
        final_binding = final_app.get("binding") if isinstance(final_app, dict) else None
        exported = prior_data.get("exported_diff")
        gates = prior_data.get("gates") or []
        if (
            not isinstance(edits, dict)
            or not edits
            or not isinstance(before, dict)
            or not isinstance(verified, str)
            or not verified
            or not isinstance(final_review, dict)
            or final_review.get("verdict") != "APPROVED"
            or not isinstance(final_binding, dict)
            or final_binding.get("diff_hash") != verified
            or _manifest_fingerprint(before) != base.get("fingerprint")
        ):
            return {"id": req_id, "reason": "evidence_unavailable"}
        if isinstance(exported, dict) and isinstance(exported.get("path"), str):
            diff_file = safe_path(safe_path(local, req_id), exported["path"])
            if not diff_file.is_file() or sha(diff_file.read_bytes()) != exported.get("sha256"):
                return {"id": req_id, "reason": "evidence_unavailable"}
        else:
            return {"id": req_id, "reason": "evidence_unavailable"}
        passed_tests = any(
            isinstance(g, dict)
            and g.get("passed") is True
            and g.get("candidate") == verified
            and type(g.get("tests")) is int
            and g["tests"] > 0
            for g in gates
        )
        if not passed_tests:
            return {"id": req_id, "reason": "evidence_unavailable"}

        paths = _differing_edits(edits, before)
        if not paths:
            return {"id": req_id, "reason": "evidence_unavailable"}
        expected = {
            path: {
                "kind": "X" if before.get(path, {}).get("kind") == "X" else "F",
                "sha256": sha(edits[path].encode()),
            }
            for path in paths
        }
        scope = final_binding.get("scope") if isinstance(final_binding.get("scope"), dict) else {}
        shared = edits.get("CHANGELOG.md") if scope.get("automatic_changelog") is True else None
        missing = [
            name
            for name, entry in expected.items()
            if current_manifest.get(name) != entry
            and not (name == "CHANGELOG.md" and new_notes(root, shared, entry, current_manifest.get(name)))
        ]
        if missing:
            return {"id": req_id, "reason": "unintegrated"}
    except STATE_ERRORS:
        return {"id": req_id, "reason": "evidence_unavailable"}
    return None


def _security_review_state(data: dict) -> tuple[bool, bool, bool]:
    """(needed, approved for the verified candidate, saved but not usable) for the task's security review.

    Whether it is needed is the approved risk as the guarded `Rules.security_review` reads it. The engine reuses
    a saved security review only when it approved this exact candidate and stops otherwise, so a saved review
    that does not match is never counted as done."""
    needed = bool(Rules.security_review(SimpleNamespace(data=data)))
    saved = data.get("security_final_review")
    if not needed or not saved:
        return needed, False, False
    approved = model_roles.security_approved(data)
    return needed, approved, not approved


def _next_roles_for_stage(cfg: dict, pipeline_name: str, data: dict) -> list[str]:
    """The roles of the next model call, from the same rule the workflow and the status view use."""
    stage = data.get("resume_stage") if data.get("stage") in INTERRUPTED else data.get("stage")
    pipelines = cfg.get("pipelines") or {}
    planned = bool((pipelines.get(pipeline_name) or {}).get("plan", True))  # as Rules.planned reads it
    security, approved, _ = _security_review_state(data)
    return model_roles.next_roles(stage, planned=planned, security=security,
                                  pending_implementation=bool(data.get("pending_implementation")),
                                  security_approved=approved, scope=data.get("refinement"),
                                  file_rules=cfg.get("file_rules"))


def _consent_roles(cfg, pipeline_name, data, next_roles):
    """Before initial scope approval the CLI checks Claude consent for the entire proposed plan."""
    detail = data.get("refinement") or {}
    if (data.get("stage") != "REFINED" or detail.get("outcome") != "ready"
            or "baseline" in data.get("approvals", {})):
        return next_roles
    security, _, _ = _security_review_state(data)
    planned = Rules.planned(SimpleNamespace(cfg=cfg, pipeline=pipeline_name))
    steps = call_budget.planned_steps(
        reviewers=model_roles.plan_review_roles(security) if planned else None,
        tests=detail.get("test_files"),
        implementer=model_roles.implementer(detail.get("implementation_files"), cfg.get("file_rules")),
        security=security,
    )
    return list(dict.fromkeys(role for _, role in steps))


def _role_providers(cfg: dict, pipeline_name: str, roles: list[str], data: dict) -> dict[str, str | None]:
    """Each role's provider as `Workflow.model_for` resolves it, or None when it cannot be resolved."""
    override = data.get("provider_override")
    providers: dict[str, str | None] = {}
    for role in roles:
        provider = None
        if "roles" in cfg:
            try:
                prof = profile(cfg, assigned_role(cfg, pipeline_name, role))
                if override:
                    name = override["provider"]
                    model = override.get("model") or (
                        prof["model"] if name == prof["provider"] else cfg["providers"][name].get("default_model")
                    )
                    if name in cfg["providers"] and valid_model(name, model):
                        provider = name
                else:
                    provider = prof["provider"]
            except (VerrunError, KeyError, TypeError):
                provider = None
        providers[role] = provider
    return providers


def _has_unknown_outcome_on_disk(task_dir: Path, data: dict, active: bool) -> bool:
    if active or data.get("stage") in CLOSED:
        return False
    clarified = set(data.get("clarified_unfinished") or ())
    crashes: list[tuple[str, str]] = []
    if task_dir.is_dir() and not task_dir.is_symlink():
        for result_path in task_dir.glob("*/result.json"):
            folder_name = result_path.parent.name
            record = call_budget.read_call(result_path)
            if record.get("unfinished") and folder_name not in clarified:
                crashes.append((folder_name, record.get("stage") or "unknown"))
    events = data.get("events") or []
    last_note = events[-1].get("note") if events and isinstance(events[-1], dict) else ""
    return stop_decisions.unclarified_unknown_outcome(data, crashes=crashes, reason=last_note)


def _task_execution_blockers(
    *,
    root: Path,
    cfg: dict,
    local: Path,
    task_id: str,
    task: dict,
    data: dict,
    blocking_deps: list[dict],
    in_cycle: bool,
    missing_sources: list[dict],
    isolated: bool,
    unattended_available: bool,
    requested_pipeline: str | None,
    args: object,
    current_source: dict | None,
    quota_snapshot: dict,
    now_epoch: int,
) -> tuple[list[str], dict]:
    blockers: list[str] = []
    if in_cycle:
        blockers.append("dependency_cycle")
    elif blocking_deps:
        blockers.append("unmet_dependencies")

    for src_issue in missing_sources:
        code = (
            "source_prerequisite_unverified"
            if src_issue["reason"] in {"source_unknown", "evidence_unavailable"}
            else "missing_required_source"
        )
        if code not in blockers:
            blockers.append(code)

    if not isolated:
        blockers.append("isolation_flag_required")
    elif not unattended_available:
        blockers.append("os_sandbox_unavailable")
    if isolated and bool((cfg.get("quality") or {}).get("java_versions")):
        blockers.append("isolated_host_jdk_unsupported")

    stage = data.get("stage", "BACKLOG")
    timing = read_timing(data, None)
    active = timing.get("activity") == "working"
    if active:
        blockers.append("active_run")

    task_dir = safe_path(local, task_id)
    if _has_unknown_outcome_on_disk(task_dir, data, active):
        blockers.append("unknown_outcome_m6")

    events = data.get("events") or []
    last_note = str(events[-1].get("note") or "") if events and isinstance(events[-1], dict) else ""

    if stage in INTERRUPTED:
        blockers.append("interrupted_stage")
        if stage == "BLOCKED" and stop_reason({"note": last_note}) == "quota":
            blockers.append("provider_quota_exhausted")

    default_pipe = cfg.get("default_pipeline", "standard")
    saved_pipe = data.get("pipeline")
    effective_pipe = saved_pipe or requested_pipeline or default_pipe
    if requested_pipeline and saved_pipe and saved_pipe != requested_pipeline:
        blockers.append("pipeline_pinned")

    roles = _next_roles_for_stage(cfg, effective_pipe, data)
    checked_roles = _consent_roles(cfg, effective_pipe, data, roles)
    assignments = _role_providers(cfg, effective_pipe, checked_roles, data)
    sub_ok, claude_ok = permissions(cfg, args) if "verrun" in cfg else (True, True)
    role_blockers = []
    for role in checked_roles:
        provider = assignments.get(role)
        reasons = []
        if provider is None:
            reasons.append("model_assignment_unknown")
        else:
            if role in roles and exhausted(quota_snapshot.get(provider), now_epoch):
                reasons.append("provider_quota_exhausted")
            if provider == "claude" and not claude_ok:
                reasons.append("claude_authorization_required")
            if provider != "local" and not sub_ok:
                reasons.append("subscription_consent_required")
        if reasons:
            role_blockers.append({"role": role, "reasons": reasons})

    for item in role_blockers:
        for reason in item["reasons"]:
            if reason not in blockers:
                blockers.append(reason)
    if "verrun" in cfg and not sub_ok and not roles and "subscription_consent_required" not in blockers:
        blockers.append("subscription_consent_required")  # a build step still leads to the next model call
    if _security_review_state(data)[2] and (data.get("resume_stage") if stage in INTERRUPTED else stage) == "FINAL_REVIEW":
        blockers.append("security_review_stale")

    if data.get("stale"):
        blockers.append("baseline_drift")
    elif isinstance(data.get("baseline"), dict):
        if current_source is not None and current_source != data["baseline"]:
            blockers.append("baseline_drift")
        else:
            spec_dir = task.get("directory")
            if isinstance(spec_dir, str) and isinstance(data.get("task_hash"), str):
                spec_path = root / spec_dir / "SPEC.md"
                try:
                    if spec_path.is_file() and sha(spec_path.read_bytes()) != data["task_hash"]:
                        blockers.append("baseline_drift")
                except OSError:
                    blockers.append("baseline_drift")

    if data.get("pending_scope"):
        blockers.append("scope_extension_requires_owner")

    approvals = data.get("approvals") if isinstance(data.get("approvals"), dict) else {}
    refinement = data.get("refinement") if isinstance(data.get("refinement"), dict) else None

    if "baseline" in approvals and data.get("model_calls") is None:
        blockers.append("legacy_uncounted_approval")

    if stage == "REFINED":
        if not refinement or refinement.get("outcome") != "ready":
            blockers.append("refinement_not_ready")
        elif "baseline" not in approvals:
            scope_files = set(refinement.get("test_files") or ()) | set(refinement.get("implementation_files") or ())
            needs_person = (
                not isolated
                or refinement.get("risk") in PERSON_RISKS
                or bool(refinement.get("test_updates"))
                or len(scope_files) > SCOPE_LIMIT_FILES
                or Rules.contract_migration_warning(SimpleNamespace(cfg=cfg), refinement)
                or untested_production(task.get("kind"), refinement, cfg["file_rules"])
            )
            if needs_person:
                blockers.append("owner_approval_required")
    elif stage in {"PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"} and (
        not isolated or (refinement or {}).get("risk") in PERSON_RISKS
    ):
        blockers.append("owner_approval_required")

    if "verrun" in cfg and (root / ".git").exists() and not data.get("patch_delivery"):
        if stage in {"BACKLOG", "REFINED", "FINAL_APPROVAL_REQUIRED"}:
            try:
                ready_info = delivery.readiness(root, cfg, task_id)
                if ready_info["state"] == delivery.BLOCKED:
                    blockers.append("delivery_not_ready")
                elif ready_info["state"] != delivery.READY:
                    blockers.append("delivery_unknown")
            except (OSError, VerrunError, subprocess.SubprocessError):
                blockers.append("delivery_unknown")

    return list(dict.fromkeys(blockers)), {"next_roles": roles, "role_blockers": role_blockers}


def inspect_queue(
    root: Path,
    cfg: dict,
    local: Path,
    *,
    tasks: dict,
    priority: str | None,
    pipeline: str | None,
    isolated: bool,
    args: object,
    state_reader: Callable[[dict], object],
    unattended_available: bool,
    now_epoch: int | None = None,
) -> dict:
    """Build the versioned, side-effect-free JSON preview for `verrun run-all --dry-run --json`."""
    now_value = int(time.time()) if now_epoch is None else int(now_epoch)
    states: dict[str, dict] = {}
    stages: dict[str, str] = {}
    unreadable_ids: list[str] = []

    for key, item in tasks.items():
        try:
            loaded = state_reader(item).data
            if not isinstance(loaded, dict) or loaded.get("stage") not in KNOWN_STAGES:
                raise ValueError("Invalid task state")
            for field in ("timing", "approvals", "refinement"):
                if field in loaded and not isinstance(loaded[field], dict):
                    raise ValueError(f"Invalid task {field}")
            for field in ("runs", "events"):
                if field in loaded and not isinstance(loaded[field], list):
                    raise ValueError(f"Invalid task {field}")
            states[key] = loaded
            stages[key] = loaded["stage"]
        except STATE_ERRORS:
            unreadable_ids.append(key)
            states[key] = {}
            stages[key] = "unknown"

    def unavailable():
        return {
            "schema_version": SCHEMA_VERSION,
            "command": "run-all",
            "dry_run": True,
            "filters": {"priority": priority, "pipeline": pipeline, "isolated": isolated},
            "queue_status": "unknown",
            "pending_count": sum(1 for s in stages.values() if s not in CLOSED),
            "first_eligible_id": None,
            "execution_ready": False,
            "execution_blockers": ["task_state_unavailable"],
            "ordering_is_conditional": True,
            "ordering_note": ORDERING_NOTE,
            "tasks": [
                {
                    "id": key,
                    "priority": item.get("priority", "P2"),
                    "kind": item.get("kind"),
                    "stage": stages[key],
                    "pipeline": states[key].get("pipeline") if isinstance(states[key], dict) else None,
                    "queue_eligible": False,
                    "dependencies": list(item.get("dependencies") or ()),
                    "blocking_dependencies": [],
                    "requires_source": list(item.get("requires_source") or ()),
                    "missing_source_prerequisites": [],
                    "next_roles": [],
                    "role_blockers": [],
                    "execution_ready": False,
                    "execution_blockers": ["task_state_unavailable"],
                }
                for key, item in sorted(
                    ((k, t) for k, t in tasks.items() if not priority or t.get("priority", "P2") == priority),
                    key=lambda pair: (pair[1].get("priority", "P2"), pair[0]),
                )
                if stages[key] not in CLOSED
            ],
        }

    if unreadable_ids:
        return unavailable()

    pending, completed = select_pending(tasks, stages, priority=priority)
    pending_ids = {key for key, _ in pending}
    closed_ids = {key for key, stage in stages.items() if stage in CLOSED}
    cyclic_ids = dependency_cycles(tasks, closed_ids)
    chosen = first_eligible(pending, completed)
    first_id = chosen[0] if chosen is not None else None

    current_source = None
    current_manifest = None
    if "workspace" in cfg and (root / ".git").exists():
        try:
            current_source = identity(root, cfg)
            current_manifest = current_source.get("manifest")
        except (OSError, ValueError, VerrunError, subprocess.SubprocessError):
            current_source = None
            current_manifest = None

    quota_snapshot = {}
    if local.is_dir():
        try:
            quota_snapshot = metrics.checkout_quota(local)
        except (OSError, ValueError, TypeError, KeyError):
            quota_snapshot = {}

    entries: list[dict] = []
    first_blockers: list[str] = []

    for key, task in pending:
        deps = list(task.get("dependencies") or ())
        blocking_deps: list[dict] = []
        for dep_id in deps:
            if dep_id in completed:
                continue
            if dep_id not in tasks:
                blocking_deps.append({"id": dep_id, "reason": "missing", "stage": None})
            elif stages.get(dep_id) == "CANCELLED":
                blocking_deps.append({"id": dep_id, "reason": "cancelled", "stage": "CANCELLED"})
            elif key in cyclic_ids and dep_id in cyclic_ids:
                blocking_deps.append({"id": dep_id, "reason": "cycle", "stage": stages.get(dep_id)})
            elif dep_id not in pending_ids:
                blocking_deps.append({"id": dep_id, "reason": "filtered_out", "stage": stages.get(dep_id)})
            else:
                blocking_deps.append({"id": dep_id, "reason": "pending", "stage": stages.get(dep_id)})

        req_sources = list(task.get("requires_source") or ())
        missing_sources = [
            issue
            for req_id in req_sources
            if (
                issue := _check_source_prerequisite(
                    root, local, tasks, req_id, states, current_manifest
                )
            )
            is not None
        ]

        in_cycle = key in cyclic_ids
        is_queue_eligible = not blocking_deps and not in_cycle
        try:
            task_blockers, role_info = _task_execution_blockers(
                root=root, cfg=cfg, local=local, task_id=key, task=task, data=states[key],
                blocking_deps=blocking_deps, in_cycle=in_cycle, missing_sources=missing_sources,
                isolated=isolated, unattended_available=unattended_available,
                requested_pipeline=pipeline, args=args, current_source=current_source,
                quota_snapshot=quota_snapshot, now_epoch=now_value,
            )
        except STATE_ERRORS:
            # A readable top-level state can still have malformed timing, run records or approval details.
            states[key], stages[key] = {}, "unknown"
            return unavailable()
        if key == first_id:
            first_blockers = list(task_blockers)

        entries.append(
            {
                "id": key,
                "priority": task.get("priority", "P2"),
                "kind": task.get("kind"),
                "stage": stages[key],
                "pipeline": states[key].get("pipeline"),
                "queue_eligible": is_queue_eligible,
                "dependencies": deps,
                "blocking_dependencies": blocking_deps,
                "requires_source": req_sources,
                "missing_source_prerequisites": missing_sources,
                "next_roles": role_info["next_roles"],
                "role_blockers": role_info["role_blockers"],
                "execution_ready": is_queue_eligible and not task_blockers,
                "execution_blockers": task_blockers,
            }
        )

    if not pending:
        queue_status = "empty"
        top_blockers: list[str] = []
    elif first_id is not None:
        queue_status = "eligible"
        top_blockers = first_blockers
    elif any(key in cyclic_ids for key, _ in pending):
        queue_status = "dependency_cycle"
        top_blockers = ["dependency_cycle"]
    else:
        queue_status = "blocked_dependencies"
        top_blockers = ["unmet_dependencies"]

    return {
        "schema_version": SCHEMA_VERSION,
        "command": "run-all",
        "dry_run": True,
        "filters": {"priority": priority, "pipeline": pipeline, "isolated": isolated},
        "queue_status": queue_status,
        "pending_count": len(pending),
        "first_eligible_id": first_id,
        "execution_ready": bool(first_id is not None and not top_blockers),
        "execution_blockers": top_blockers,
        "ordering_is_conditional": True,
        "ordering_note": ORDERING_NOTE,
        "tasks": entries,
    }
