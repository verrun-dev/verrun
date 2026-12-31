"""Read checkout facts and render batch previews. Decisions live in batch_decisions, batch_next and batch_policy.

The live `run-all` command and both previews share select_pending and first_eligible. Inspection
never takes a task lock, creates a sandbox, starts a model or modifies checkout state.
"""
from collections.abc import Callable
from dataclasses import replace
from functools import cached_property
import json
import os
from pathlib import Path
import subprocess
import time

from .. import call_budget, commit, delivery, metrics
from ..core import INTERRUPTED, TRANSITIONS, VerrunError, identity, safe_path, sha
from ..source_requirements import missing_files, required_files
from ..task_views import stop_decisions
from ..timing import read_timing
from . import batch_decisions as decisions, batch_next
from .automatic_run import permissions
from .batch_decisions import CLOSED, dependency_cycles, first_eligible, select_pending
from .batch_policy import (_consent_roles, _next_roles_for_stage, _role_providers, _security_review_state,
                           approval_blocker)

SCHEMA_VERSION = 1
KNOWN_STAGES = frozenset(TRANSITIONS) | INTERRUPTED
STATE_ERRORS = (OSError, ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError, VerrunError)

ORDERING_NOTE = (
    "Only first_eligible_id is selected now. Any subsequent order is conditional on preceding "
    "tasks completing and any required source changes being integrated."
)


def _readable(task):
    """The task with two lists of IDs that can be compared. Anything else saved there names no task, so it is never
    met."""
    needs, after = task.get("requires_source", []), task.get("dependencies") or []
    if not (isinstance(needs, list) and all(isinstance(key, str) for key in needs)):  # what the engine refuses
        needs = [json.dumps(needs)]
    try:
        set(after)
    except TypeError:
        after = [json.dumps(after)]
    return {**task, "requires_source": needs, "dependencies": after}


def preview_lines(
    pending: list[tuple[str, dict]],
    stages: dict[str, str],
    completed: set[str],
    inspect: Callable[[], dict] | None = None,
) -> list[str]:
    """The short text view. It reads the checkout, with inspect, only when the first task requires source."""
    pending = [(key, _readable(task)) for key, task in pending]
    waiting = dict(pending)
    cyclic = dependency_cycles(waiting, set())
    waits = {key: decisions.blocking_dependencies(key, task["dependencies"], stages, waiting.keys(), cyclic)
             for key, task in pending}
    lines = []
    for key, task in pending:
        unmet = sorted({batch_next.unmet(dependency) for dependency in waits[key]})
        sources = task["requires_source"]
        lines.append(
            f"[VERRUN] Batch preview · {key} · {stages[key]}"
            + (f" · waiting for {', '.join(unmet)}" if unmet else "")
            + (f" · requires source from {', '.join(sources)}" if sources else "")
        )
    first = first_eligible(pending, completed)
    if first and first[1]["requires_source"] and inspect:
        note = inspect()["ordering_note"]
        note = None if note == ORDERING_NOTE else note
    else:
        note = batch_next.note(first, pending, stages, waits, None)
    return [*lines, f"[VERRUN] {note}"] if note else lines


class _Checkout:
    """What one preview reads from the checkout: each fact once, and only when a task needs it."""

    def __init__(self, root, cfg, states, source):
        self.root, self.cfg, self.states, self.source = root, cfg, states, source
        self.parts, self.approved = {}, {}

    @cached_property
    def clean(self):
        """Whether the last commit holds the source files. None when that cannot be read."""
        return {delivery.READY: True, delivery.BLOCKED: False}.get(delivery.readiness(self.root, self.cfg)["state"])

    @cached_property
    def branches(self):
        """The full name of every local task branch, or None when Git cannot tell."""
        try:
            prefix = "refs/heads/" + commit.branch("")
            return set(commit.text(self.root, "for-each-ref", "--format=%(refname)", prefix).split())
        except (OSError, VerrunError, subprocess.SubprocessError):
            return None

    def delivery_ready(self, task_id, data):
        """True if no delivery check applies or it passed, False if blocked, None if not verifiable."""
        if (data["stage"] not in {"BACKLOG", "REFINED", "FINAL_APPROVAL_REQUIRED"} or data.get("patch_delivery")
                or "verrun" not in self.cfg or not (self.root / ".git").exists()):
            return True
        if not self.clean or self.branches is None:
            return False if self.clean is False else None
        return "refs/heads/" + commit.branch(task_id) not in self.branches

    def part(self, key):
        """What is here of one finished part."""
        if key not in self.parts:
            self.parts[key] = self._read_part(key)
        return self.parts[key]

    def _read_part(self, key):
        if self.source is None:
            return batch_next.Source(key, "source_unknown")
        from ..workflow import Workflow  # slow to load, and only a finished part needs it
        # The check that lets a task start also decides here. All it reads of the waiting task is this link, so damage
        # in that task's own state is not taken for damage in the finished part.
        receiver = object.__new__(Workflow)
        receiver.root, receiver.cfg, receiver.task = self.root, self.cfg, {"id": None, "dependencies": [key]}
        try:
            approved, shared = required_files(receiver, key)
            before, now = self.states[key]["baseline"]["manifest"], self.source["manifest"]
            missing = tuple(missing_files(self.root, approved, shared, now))
            changed = tuple(path for path in missing if _content(now.get(path)) not in
                            (_content(before.get(path)), _content(approved[path])))
        except STATE_ERRORS:
            return batch_next.Source(key, "evidence_unavailable")
        self.approved[key] = approved
        return batch_next.Source(key, missing=missing, changed=changed)

    def with_branch(self, part):
        """The same part with what Git knows about its missing files and its branch, which only the next step needs."""
        if not part.missing:
            return part
        try:
            return replace(part, uncommitted=self._uncommitted(part.missing), branch=self._branch(part.id))
        except (OSError, VerrunError, subprocess.SubprocessError):
            return part  # no answer is not an answer: the branch stays unknown

    def _uncommitted(self, paths):
        """Which of these files hold something here or in the index that the last commit does not. A merge overwrites
        an ignored file without a word, so those count too."""
        listed = commit.git(self.root, "--no-optional-locks", "status", "--porcelain", "-z", "--no-renames",
                            "--untracked-files=all", "--ignored", "--", *paths, local_only=True).stdout
        return tuple(os.fsdecode(entry)[3:] for entry in listed.split(b"\0") if entry)

    def _branch(self, key):
        """Where the branch of a finished part stands. The name is the one a next step gives, read as Git reads it."""
        name, approved = commit.branch(key), self.approved[key]
        if self.branches is None:
            return "unknown"
        if "refs/heads/" + name not in self.branches:
            return "gone"
        tree = commit.tree(self.root, name, local_only=True)
        kept = {path: entry for path, entry in approved.items() if entry}
        if (tree.keys() & (approved.keys() - kept.keys())
                or commit.manifest_differences(self.root, tree, kept, local_only=True)):
            return "other"
        found = commit.git(self.root, "merge-base", "--is-ancestor", name, "HEAD", check=False, local_only=True)
        return {0: "merged", 1: "unmerged"}.get(found.returncode, "unknown")


def _content(entry):
    """The bytes of a manifest entry by their hash. None when there is no file."""
    return None if entry is None or entry["kind"] == "M" else entry["sha256"]


def _source_issue(checkout, task, key, stages):
    """Why the source of a required part does not count as present, or None when it does."""
    if key not in stages:
        reason = "missing_task"
    elif stages[key] != "COMPLETED":
        reason = "incomplete_task"
    elif key not in task["dependencies"]:  # the engine verifies no source from outside the dependencies
        reason = "evidence_unavailable"
    else:
        part = checkout.part(key)
        reason = part.reason or ("unintegrated" if part.missing else None)
    return {"id": key, "reason": reason} if reason else None


def has_unknown_outcome_on_disk(task_dir: Path, data: dict, active: bool) -> bool:
    if active or data.get("stage") in CLOSED:
        return False
    return unresolved_call(task_dir, data)


def unresolved_call(task_dir: Path, data: dict) -> bool:
    """Also usable before recovering a local commit for a closed task."""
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


def _task_execution_blockers(*, root, cfg, local, task_id, task, data, blocking_deps, in_cycle, missing_sources,
                             batch, checkout):
    active = read_timing(data, None)["activity"] == "working"
    facts = decisions.Observations(
        source=checkout.source,
        spec_changed=_spec_changed(root, task, data, checkout.source),
        active=active,
        unknown_outcome=has_unknown_outcome_on_disk(safe_path(local, task_id), data, active),
        delivery_ready=checkout.delivery_ready(task_id, data),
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
        "dependencies": list(task["dependencies"]),
        "blocking_dependencies": blocking_deps or [],
        "requires_source": list(task["requires_source"]),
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

    queue = {key: _readable(task) for key, task in tasks.items()}
    pending, completed = select_pending(queue, stages, priority=priority)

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
    cyclic_ids = dependency_cycles(queue, closed_ids)
    chosen = first_eligible(pending, completed)
    first_id = chosen[0] if chosen is not None else None

    current_source = None
    if "workspace" in cfg and (root / ".git").exists():
        try:
            current_source = identity(root, cfg)
        except (OSError, ValueError, VerrunError, subprocess.SubprocessError):
            current_source = None
    checkout = _Checkout(root, {**cfg, "tasks": tasks}, states, current_source)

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
            key, task["dependencies"], stages, pending_ids, cyclic_ids,
        )
        try:
            missing_sources = [issue for req in task["requires_source"]
                               if (issue := _source_issue(checkout, task, req, stages))]
            blockers, roles = _task_execution_blockers(
                root=root, cfg=cfg, local=local, task_id=key, task=task, data=states[key],
                blocking_deps=blocking_deps, in_cycle=key in cyclic_ids, missing_sources=missing_sources,
                batch=batch, checkout=checkout,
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
    if chosen is not None:
        for dependency in chosen[1]["dependencies"]:
            checkout.parts[dependency] = checkout.with_branch(checkout.part(dependency))
    started = [key for key, data in states.items() if stages[key] not in CLOSED and data.get("approvals")
               and current_source is not None and data.get("baseline") == current_source]
    waits = {entry["id"]: entry["blocking_dependencies"] for entry in entries}
    if note := batch_next.note(chosen, pending, stages, waits, checkout.parts, started):
        result["ordering_note"] = note
    if java_problem:
        result["isolated_java_problem"] = java_problem
    elif java_note:
        result["isolated_java_note"] = java_note
    return result
