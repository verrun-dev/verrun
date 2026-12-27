"""Read checkout facts and render batch previews. Decisions live in batch_decisions and batch_policy.

The live `run-all` command and both previews share select_pending and first_eligible. Inspection
never takes a task lock, creates a sandbox, starts a model or modifies checkout state.
"""
from collections.abc import Callable
from pathlib import Path
import subprocess
import time

from .. import call_budget, delivery, metrics
from ..commit import differing as _differing_edits, fingerprint as _manifest_fingerprint
from ..core import INTERRUPTED, TRANSITIONS, VerrunError, identity, safe_path, sha
from ..source_requirements import new_notes
from ..task_views import stop_decisions
from ..timing import read_timing
from . import batch_decisions as decisions
from .automatic_run import permissions
from .batch_decisions import CLOSED, dependency_cycles, first_eligible, select_pending
from .batch_policy import (_consent_roles, _next_roles_for_stage, _role_providers, _security_review_state,
                           approval_blocker)

SCHEMA_VERSION = 1
KNOWN_STAGES = frozenset(TRANSITIONS) | INTERRUPTED
STATE_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, VerrunError)

ORDERING_NOTE = (
    "Only first_eligible_id is selected now. Any subsequent order is conditional on preceding "
    "tasks completing and any required source changes being integrated."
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


def has_unknown_outcome_on_disk(task_dir: Path, data: dict, active: bool) -> bool:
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


def _spec_changed(root, task, data, source):
    if data.get("stale") or source is None or source != data.get("baseline"):
        return False
    directory, saved = task.get("directory"), data.get("task_hash")
    if not isinstance(directory, str) or not isinstance(saved, str):
        return False
    spec = root / directory / "SPEC.md"
    try:
        return spec.is_file() and sha(spec.read_bytes()) != saved
    except OSError:
        return True


def _delivery_ready(root, cfg, task_id, data):
    """True if no delivery check applies or it passed, False if blocked, None if not verifiable."""
    if (data["stage"] not in {"BACKLOG", "REFINED", "FINAL_APPROVAL_REQUIRED"} or data.get("patch_delivery")
            or "verrun" not in cfg or not (root / ".git").exists()):
        return True
    try:
        state = delivery.readiness(root, cfg, task_id)["state"]
        return {delivery.READY: True, delivery.BLOCKED: False}.get(state)
    except (OSError, VerrunError, subprocess.SubprocessError):
        return None


def _task_execution_blockers(*, root, cfg, local, task_id, task, data, blocking_deps, in_cycle, missing_sources,
                             batch, current_source):
    active = read_timing(data, None)["activity"] == "working"
    facts = decisions.Observations(
        source=current_source,
        spec_changed=_spec_changed(root, task, data, current_source),
        active=active,
        unknown_outcome=has_unknown_outcome_on_disk(safe_path(local, task_id), data, active),
        delivery_ready=_delivery_ready(root, cfg, task_id, data),
    )
    pipeline = data.get("pipeline") or batch.pipeline or cfg.get("default_pipeline", "standard")
    roles = _next_roles_for_stage(cfg, pipeline, data)
    assignments = _role_providers(cfg, pipeline, _consent_roles(cfg, pipeline, data, roles), data)
    blocked = decisions.role_blockers(batch, roles, assignments)
    stage = data.get("resume_stage") if data["stage"] in INTERRUPTED else data["stage"]
    blockers = decisions.execution_blockers(
        batch, facts, data, in_cycle=in_cycle, blocking_deps=blocking_deps, missing_sources=missing_sources,
        next_roles=roles, blocked_roles=blocked, stale_security=stage == "FINAL_REVIEW" and _security_review_state(data)[2],
        approval_blocker=approval_blocker(cfg, task, data, batch.isolated),
    )
    return blockers, {"next_roles": roles, "role_blockers": blocked}


def _entry(key, task, data, blockers, *, eligible=False, blocking_deps=None, missing_sources=None, roles=None):
    return {
        "id": key,
        "priority": task.get("priority", "P2"),
        "kind": task.get("kind"),
        "stage": data.get("stage", "unknown"),
        "pipeline": data.get("pipeline"),
        "queue_eligible": eligible,
        "dependencies": list(task.get("dependencies") or ()),
        "blocking_dependencies": blocking_deps or [],
        "requires_source": list(task.get("requires_source") or ()),
        "missing_source_prerequisites": missing_sources or [],
        **(roles or {"next_roles": [], "role_blockers": []}),
        "execution_ready": eligible and not blockers,
        "execution_blockers": blockers,
    }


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

    pending, completed = select_pending(tasks, stages, priority=priority)

    def document(status, entries, blockers, first_id=None, count=None):
        return {
            "schema_version": SCHEMA_VERSION,
            "command": "run-all",
            "dry_run": True,
            "filters": {"priority": priority, "pipeline": pipeline, "isolated": isolated},
            "queue_status": status,
            "pending_count": len(entries) if count is None else count,
            "first_eligible_id": first_id,
            "execution_ready": first_id is not None and not blockers,
            "execution_blockers": blockers,
            "ordering_is_conditional": True,
            "ordering_note": ORDERING_NOTE,
            "tasks": entries,
        }

    def unavailable():
        blockers = ["task_state_unavailable"]
        entries = [_entry(key, task, states[key], blockers) for key, task in pending]
        return document("unknown", entries, blockers, count=sum(s not in CLOSED for s in stages.values()))

    if unreadable_ids:
        return unavailable()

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

    java_problem = java_note = None
    unsupported_build = False
    if isolated and pending:
        from ..verification import isolated_java
        try:
            if isolated_java.plan(root, cfg.get("quality") or {}):
                java_note = isolated_java.PREVIEW
        except VerrunError as error:
            java_problem = str(error)
            unsupported_build = isinstance(error, isolated_java.UnsupportedBuild)

    subscription, claude = permissions(cfg, args) if "verrun" in cfg else (True, True)
    batch = decisions.Batch(
        isolated=isolated, unattended_available=unattended_available,
        host_jdk=bool(java_problem), unsupported_build=unsupported_build, pipeline=pipeline,
        subscription=subscription, claude=claude, quota=quota_snapshot, now_epoch=now_value,
    )
    entries = []
    first_blockers = []
    for key, task in pending:
        blocking_deps = decisions.blocking_dependencies(
            key, task.get("dependencies") or (), stages, pending_ids, cyclic_ids,
        )
        missing_sources = []
        for req in task.get("requires_source") or ():
            issue = _check_source_prerequisite(root, local, tasks, req, states, current_manifest)
            if issue is not None:
                missing_sources.append(issue)
        try:
            blockers, roles = _task_execution_blockers(
                root=root, cfg=cfg, local=local, task_id=key, task=task, data=states[key],
                blocking_deps=blocking_deps, in_cycle=key in cyclic_ids, missing_sources=missing_sources,
                batch=batch, current_source=current_source,
            )
        except STATE_ERRORS:
            # Readable JSON may still contain unusable timing, run records or approval details.
            states[key], stages[key] = {}, "unknown"
            return unavailable()
        if key == first_id:
            first_blockers = blockers
        entries.append(_entry(key, task, states[key], blockers, eligible=not blocking_deps and key not in cyclic_ids,
                              blocking_deps=blocking_deps, missing_sources=missing_sources, roles=roles))

    status, blockers = decisions.queue_status(pending, first_id, first_blockers, cyclic_ids)
    result = document(status, entries, blockers, first_id)
    if java_problem:
        result["isolated_java_problem"] = java_problem
    elif java_note:
        result["isolated_java_note"] = java_note
    return result
