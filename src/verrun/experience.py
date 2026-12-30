"""Select at most four relevant, role-specific reminders for a new task in this checkout."""
from pathlib import Path

from .core import STAGE_ROLES, VerrunError
from .discovery import listed_paths
from .experience_signals import MAX_RECORDS, _clean_timestamp, _epoch, _merge_records, _normalize_paths
from .experience_store import STORE_PATH, _lessons_enabled, _valid_dir, available, carry, remember
from .experience_tips import TIPS

__all__ = ["MAX_RECORDS", "STORE_PATH", "TIPS", "carry", "remember", "context", "pin"]


MAX_TIPS = 4
MAX_BYTES = 768


HEADING = "Local task experience (advisory only, subordinate to the approved scope and rules)"


GENERIC_ROOTS = frozenset({"src", "test", "tests", "lib", "app", "pkg", "docs", "internal", "cmd"})
VALID_ROLES = frozenset(STAGE_ROLES)


def pin(flow):
    """Capture the small set of local signals once. The model sees only the corresponding fixed tips."""
    if "attempt" not in flow.data:
        flow.data["experience_context"] = ([] if flow.data.get("lesson_context") == []
                                           else available(flow.root, flow.task["id"]))


def _pair_rank(record_path, target_path, base_rank):
    if record_path == target_path:
        return base_rank, record_path.count("/") + 1
    if "/" not in record_path or "/" not in target_path:
        return None
    r_dirs = record_path.split("/")[:-1]
    t_dirs = target_path.split("/")[:-1]
    if r_dirs == t_dirs:
        return 2, len(r_dirs)
    shorter = min(len(r_dirs), len(t_dirs))
    if r_dirs[:shorter] == t_dirs[:shorter]:
        if shorter >= 2 or r_dirs[0].casefold() not in GENERIC_ROOTS:
            return 3, shorter
    elif r_dirs[0] == t_dirs[0] and r_dirs[0].casefold() not in GENERIC_ROOTS:
        return 3, 1
    return None


def _scope_match(record_paths, targets, leads):
    best_rank = None
    best_near = 0
    covered = 0
    for base_rank, group in ((0, targets), (1, leads)):
        for target in group:
            matched_target = False
            for rpath in record_paths:
                hit = _pair_rank(rpath, target, base_rank)
                if hit is None:
                    continue
                rank, near = hit
                if rank < 2:
                    matched_target = True
                if best_rank is None or (rank, -near) < (best_rank, -best_near):
                    best_rank, best_near = rank, near
            if matched_target:
                covered += 1
    if best_rank is None:
        return None, 0, 0
    return best_rank, best_near, covered


def _flow_paths(flow, role, evidence):
    data = getattr(flow, "data", None)
    data = data if isinstance(data, dict) else {}
    task = getattr(flow, "task", None)
    task = task if isinstance(task, dict) else {}
    detail = data.get("refinement")
    source = detail if isinstance(detail, dict) else task
    raw_targets = [p for key in ("paths", "test_files", "implementation_files")
                   for p in (source.get(key) or ()) if isinstance(p, str)]
    raw_leads = []
    if role == "refiner" and isinstance(evidence, dict):
        for key in (
            "Existing tests to inspect (unapproved)",
            "Suggested context paths",
            "Read-only context paths (closed to implementation_files and test_files; use paths only)",
        ):
            text = evidence.get(key)
            if isinstance(text, str):
                raw_targets.extend(text.splitlines())
        baseline = data.get("baseline")
        manifest = baseline.get("manifest") if isinstance(baseline, dict) else None
        existing = ({name for name, info in manifest.items()
                     if isinstance(info, dict) and info.get("kind") != "M"}
                    if isinstance(manifest, dict) else None)
        targeted = evidence.get("Targeted discovery")
        if isinstance(targeted, str):
            raw_leads.extend(p for p in listed_paths(targeted) if existing is None or p in existing)
        for key, text in evidence.items():
            if isinstance(key, str) and key.startswith("Git co-change hints") and isinstance(text, str):
                raw_leads.extend(line.split(" changed with ", 1)[0]
                                 for line in text.splitlines() if " changed with " in line)
    return _normalize_paths(raw_targets), _normalize_paths(raw_leads)


def context(flow, role, evidence=None, *, max_items=MAX_TIPS, max_bytes=MAX_BYTES):
    """Render fixed, scope-matched experience lines for `role`, or `""` when none apply."""
    try:
        if role not in VALID_ROLES or type(max_items) is not int or type(max_bytes) is not int:
            return ""
        if max_items <= 0 or max_bytes <= 0:
            return ""
        data = getattr(flow, "data", None)
        data = data if isinstance(data, dict) else {}
        if "attempt" in data or data.get("lesson_context") == []:
            return ""
        approvals = data.get("approvals")
        approvals = approvals if isinstance(approvals, dict) else {}
        root = getattr(flow, "root", None)
        cfg = getattr(flow, "cfg", None)
        if root is None or not _lessons_enabled(root, cfg):
            return ""
        base = Path(root)
        if not _valid_dir(base):
            return ""
        targets, leads = _flow_paths(flow, role, evidence)
        if not targets and not leads:
            return ""
        baseline_app = approvals.get("baseline")
        cutoff = _clean_timestamp(baseline_app.get("at")) if isinstance(baseline_app, dict) else ""
        task = getattr(flow, "task", None)
        task_id = task.get("id") if isinstance(task, dict) else None
        # An older approval never grants permission to inject new guidance on resume.
        if "experience_context" not in data and ("baseline" in data or approvals):
            return ""
        if "experience_context" in data:
            records = _merge_records([], data["experience_context"][:MAX_RECORDS])
        else:
            records = available(base, task_id)
        if cutoff:
            records = [r for r in records if not (r["at"] and r["at"] > cutoff)]
        if not records:
            return ""
        grouped = {}
        for record in records:
            code = record["code"]
            title, tip, roles = TIPS[code]
            if role not in roles:
                continue
            rank, near, covered = _scope_match(record["paths"], targets, leads)
            if rank is None:
                continue
            stamp = _epoch(record["at"])
            if code not in grouped:
                grouped[code] = [rank, 1, near, covered, stamp]
            else:
                state = grouped[code]
                state[0] = min(state[0], rank)
                state[1] += 1
                state[2] = max(state[2], near)
                state[3] = max(state[3], covered)
                state[4] = max(state[4], stamp)
        if not grouped:
            return ""
        ordered = sorted(grouped.items(),
                         key=lambda item: (item[1][0], -item[1][1], -item[1][2], -item[1][3], -item[1][4], item[0]))
        lines = []
        used_bytes = 0
        for code, _ in ordered:
            title, tip, _ = TIPS[code]
            line = f"- {title}: {tip}"
            added = len(line.encode("utf-8")) + (1 if lines else 0)
            if len(lines) >= max_items or used_bytes + added > max_bytes:
                continue
            lines.append(line)
            used_bytes += added
        return "\n".join(lines)
    except (VerrunError, OSError, ValueError, TypeError, KeyError, RecursionError, AttributeError):
        return ""
