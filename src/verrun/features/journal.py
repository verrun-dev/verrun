"""Project a private order onto one user-visible request, without registering the parts in the caller's queue."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import math
import re

from .. import commit, experience, lesson_review, metrics, progress
from ..core import now, require, safe_path
from ..correction_metrics import reason_counts
from ..log_safety import diagnostic_line
from . import archive, receipts

_active = ContextVar("managed_feature", default=None)


def _title(value):
    # Truncation may expose a trailing space. Keep the saved label stable on the next read.
    return diagnostic_line(diagnostic_line(value)[:140])


def _label(value, fallback="unknown"):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", value):
        return diagnostic_line(value)
    return fallback


def call(record):
    """Keep the measurements needed by report --stats, including failed calls but no free text."""
    result = {field: _label(record.get(field)) for field in ("provider", "role", "stage")}
    result["usage"] = {paths[0][0]: number for name, paths in metrics.TOKEN_FIELDS.items()
                       if (number := metrics.reported(record, name)) is not None}
    if "failure" in record:
        result["failure"] = True
    return result


def _part(task, part, state, revision):
    stage = state.get("stage", "BACKLOG")
    stopped = [e for e in state.get("events", []) if e.get("to") in metrics.STOPS and e.get("from") != e["to"]]
    info = {"id": part["id"], "title": _title(task["title"]), "stage": _label(stage),
            "requirements": [diagnostic_line(x)[:96] for x in part["requirements"]],
            "dependencies": part["dependencies"], "commit": revision, "calls": len(state.get("runs", [])),
            "corrections": state.get("corrections", 0), "test_corrections": state.get("red_corrections", 0),
            "stops": len(stopped), "reasons": [_label(metrics.stop_reason(e)) for e in stopped]}
    if revision:
        require(stage == "COMPLETED", "Missing completed part")
        evidence = {}
        candidate = state.get("verified_candidate")
        if candidate:
            evidence = commit.candidate_evidence(state, candidate)
        exception = state.get("approvals", {}).get("final", {}).get("exception") == "external_evidence"
        binding = state.get("approvals", {}).get("final", {}).get("binding", {})
        info.update(profile=_label((binding.get("strictness") or {}).get("profile")),
                    verification=_label(state.get("refinement", {}).get("verification")).upper(),
                    tests=evidence.get("tests"), review=_label(evidence.get("final_review")),
                    exception=exception, verified=metrics.verified_delivery(state))
    return info


def active_branch(target):
    """Display the managed branch while keeping the stable invocation in approval history."""
    current = _active.get()
    if current and current.target == target and "slug" in current.meta:
        return "verrun/" + current.meta["slug"]


def activity(flow, phase=None):
    """Refresh the last observed step without scanning the other parts or reading back a receipt."""
    current = _active.get()
    if current is None or current.target != flow.root or not current.latest:
        return
    item = current.latest
    index = item["integrated"]
    if item["stage"] != "RUNNING" or index >= len(item["parts"]):
        return
    part = item["parts"][index]
    stage = flow.data["stage"]
    observed = phase or stage
    if part["id"] != flow.task["id"] or not receipts.valid_activity(stage, observed):
        return
    # BUILD_PERMISSION is emitted by the terminal question itself. Never count a
    # cached permit, an isolated check or the confirmation of the entire plan.
    question = phase == "BUILD_PERMISSION" and "separate_build_questions" in current.meta
    if question:
        current.meta["separate_build_questions"] += 1
    elif observed == part.get("activity") and stage == part["stage"]:
        return
    try:
        safe_path(current.root, f".verrun/local/features/{current.key}")
        parts = item["parts"].copy()
        parts[index] = dict(part, stage=stage, activity=observed)
        latest = dict(item, parts=parts, updated=now())
        if question:
            latest["separate_build_questions"] = current.meta["separate_build_questions"]
        receipts.save(current.local, latest)
        current.latest = latest
    except receipts.ERRORS:
        pass  # The ordinary checkpoint retries the full snapshot. Display never decides a gate.


def checkpoint(target, applied):
    """Called only after Integration rechecked the new private tip. Observers cannot approve a part."""
    current = _active.get()
    if current and current.target == target:
        current.update("RUNNING", applied)


def precheck_failed(target, task_id, reason):
    """A source check can stop before the part has a workflow transition."""
    current = _active.get()
    if current is None or current.target != target:
        return False
    # Only the current invocation records this observation. Never replay it as a gate.
    current.meta["precheck_stop"] = {"part": task_id, "reason": reason}
    return True


class Journal:
    def __init__(self, root, key, record, batch, args, resume):
        self.root = root
        self.target = batch.root
        self.batch = batch
        self.local = safe_path(root, ".verrun/local")
        self.home = receipts.folder(self.local, key)
        self.applied = []
        self.latest = None
        self.states = []
        self.key = key
        title = getattr(args, "description", "") or ""
        first = batch.cfg["tasks"][batch.parts[0]["id"]]
        title = title.strip().split("\n")[0].lstrip("# ").strip() or first["title"]
        self.meta = dict(schema=1, id=key, title=_title(title), kind=first["kind"],
                         start=record["start"], pin=record["pin"], started=now(), resumes=0,
                         acceptance=batch.plan["acceptance"] is not None, request=None,
                         scaffold=batch.plan["start"] if batch.plan["start"] != record["start"] else None)
        if "slug" in record:
            self.meta.update(slug=record["slug"], title=_title(record["title"]))
        self.composition = getattr(args, "composition_runs", [])
        if resume:
            self.applied = batch.preview()["applied"]
            if (self.home / "receipt.json").exists():
                previous = receipts.read(self.local, key)
                require(previous["pin"] == record["pin"] and previous["start"] == record["start"],
                        "Feature receipt belongs to another order")
                self.meta.update({k: previous[k] for k in ("started", "title", "resumes", "request")})
                if "separate_build_questions" in previous:
                    self.meta["separate_build_questions"] = previous["separate_build_questions"]
                self.composition = previous["runs"][:previous["composition_calls"]]
            self.meta["resumes"] += 1
        else:
            self.meta["separate_build_questions"] = 0
            if getattr(args, "description", None):
                self.meta["request"] = archive.document(self.home, "REQUEST", args.description)

    def snapshot(self, stage, applied):
        safe_path(self.root, f".verrun/local/features/{self.key}")
        self.applied = list(applied)
        parts, states, runs, reasons = [], [], list(self.composition), Counter()
        local = self.batch.local
        for index, part in enumerate(self.batch.parts):
            key = part["id"]
            file = safe_path(local, f"{key}/state.json")
            state = metrics.read_state(file) if file.exists() else {}
            revision = applied[index] if index < len(applied) else None
            info = _part(self.batch.cfg["tasks"][key], part, state, revision)
            if revision and stage == "RETURNING":
                info["documents"] = archive.collect(self.home, local, key, state)
            runs.extend(map(call, state.get("runs", [])))
            reasons.update(reason_counts(state.get("correction_history", [])))
            parts.append(info)
            states.append(state)
        changed = None
        if stage == "RETURNING":
            result = commit.git(self.target, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z",
                                "--no-renames", self.meta["start"], applied[-1], "--", local_only=True)
            changed = result.stdout.count(b"\0")
        self.states = states
        timing = [s.get("timing", {}).get("active_seconds") for s in states]
        active = sum(timing) if all(type(t) in (int, float) and math.isfinite(t) for t in timing) else None
        interventions = [metrics.autonomy_of(s) for s in states]
        return dict(self.meta, changed_files=changed, stage=stage, updated=now(), runs=runs,
                    composition_calls=len(self.composition),
                    active_seconds=active, correction_reasons=dict(reasons), parts=parts, integrated=len(applied),
                    tip=applied[-1] if stage == "RETURNING" else None,
                    scope_files=len({p for part in self.batch.parts for p in
                                     part["test_files"] + part["implementation_files"]}),
                    interventions={k: sum(row["interventions"][k] for row in interventions)
                                   for k in metrics.AUTONOMY_KINDS if all(k in row["interventions"] for row in interventions)},
                    autonomous=all(row["autonomous"] for row in interventions))

    def update(self, stage, applied):
        self.latest = None
        try:
            item = self.snapshot(stage, applied)
            receipts.save(self.local, item)
            self.latest = item
            return item
        except receipts.ERRORS:
            progress.say("[VERRUN] Could not refresh the local feature report. The private work is preserved.")

    def delivered(self, item):
        if item:
            try:
                safe_path(self.root, ".verrun/local")
                if lesson_review.enabled(self.batch.cfg):
                    saved = experience.remember(self.root, self.key, self.states)
                    for part in item["parts"]:
                        source = f"{self.key}:{part['id']}"
                        part["experience"] = [r["code"] for r in saved if r["source"] == source]
                receipts.save(self.local, dict(item, stage="COMPLETED", updated=now()))
                progress.say(f"[VERRUN] {item['title']} · {len(item['parts'])} parts · {len(item['runs'])} model calls")
                progress.say(f"[VERRUN] Full report · .verrun/local/features/{self.key}/REPORT.md")
                return
            except receipts.ERRORS:
                pass
        progress.say("[VERRUN] Branch delivered. Receipt incomplete. Do not repeat the delivery.")


@contextmanager
def observing(log):
    token = _active.set(log)
    try:
        if log:
            log.update("RUNNING", log.applied)
        yield
    finally:
        _active.reset(token)
