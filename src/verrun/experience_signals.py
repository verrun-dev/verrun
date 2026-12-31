"""Turn completed task records into bounded, deduplicated correction signals."""
from datetime import datetime, timezone
import re

from .core import VerrunError, relative_path
from .experience_tips import TIPS
from .intake import CHANGELOG
from .providers import redact
from .stop_notes import stop_reason


MAX_RECORDS = 48
MAX_PATHS = 24
REFINEMENT_RETRY_CODES = ("refinement_scope", "refinement_format", "invalid_model_answer")


TASK_KEY = re.compile(r"[FR]\d{3,6}")
SOURCE_KEY = re.compile(r"(?:(?:feature-[0-9a-f]{12}|origin):)?[FR]\d{3,6}")


_STOP_CODES = {
    "refinement_format": "refinement_format",
    "refinement_scope": "refinement_scope",
    "outside_scope": "outside_scope",
    "writer_no_changes": "writer_no_changes",
    "test_source_missing": "test_source_missing",
    "missing_evidence": "missing_evidence",
    "review_evidence": "missing_evidence",
    "invalid_model_answer": "invalid_model_answer",
    "red_limit": "red_correction",
    "correction_limit": "green_failure",
    "plan_revision_limit": "plan_revision",
}


def _clean_path(value):
    if (not isinstance(value, str) or not (0 < len(value) <= 240)
            or not value.isprintable() or value.endswith("/") or "//" in value):
        return None
    if redact(value) != value or value.casefold().startswith(".verrun/"):
        return None
    try:
        relative_path(value)
    except (VerrunError, TypeError, ValueError):
        return None
    return value


def _normalize_paths(candidates):
    cleaned = []
    seen = set()
    for item in candidates:
        path = _clean_path(item)
        if path is not None and path not in seen:
            seen.add(path)
            cleaned.append(path)
    cleaned.sort()
    without_changelog = [p for p in cleaned if p.casefold() != CHANGELOG.casefold()]
    return without_changelog[:MAX_PATHS]


def _clean_timestamp(value):
    if not isinstance(value, str) or not (0 < len(value) <= 40) or not value.isprintable():
        return ""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return ""


def _epoch(iso_text):
    if not iso_text:
        return 0.0
    try:
        return datetime.fromisoformat(iso_text).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0.0


def _state_timestamp(state):
    candidates = []
    approvals = state.get("approvals")
    if isinstance(approvals, dict):
        final = approvals.get("final")
        if isinstance(final, dict):
            candidates.append(_clean_timestamp(final.get("at")))
    commit_info = state.get("engine_commit")
    if isinstance(commit_info, dict):
        candidates.append(_clean_timestamp(commit_info.get("at")))
    events = state.get("events")
    if isinstance(events, list):
        for event in reversed(events):
            if isinstance(event, dict) and (stamp := _clean_timestamp(event.get("at"))):
                candidates.append(stamp)
                if event.get("to") == "COMPLETED":
                    break
    valid = [stamp for stamp in candidates if stamp]
    return max(valid) if valid else ""


def _task_scope_paths(state):
    raw = []
    refinement = state.get("refinement")
    if isinstance(refinement, dict):
        for key in ("implementation_files", "test_files", "delete_files"):
            items = refinement.get(key)
            if isinstance(items, list):
                raw.extend(items)
    edits = state.get("edits")
    derived = state.get("derived")
    derived_keys = set(derived) if isinstance(derived, dict) else set()
    if isinstance(edits, dict):
        raw.extend(path for path in edits if path not in derived_keys)
    approvals = state.get("approvals")
    if isinstance(approvals, dict):
        for gate in ("final", "plan", "baseline"):
            entry = approvals.get(gate)
            binding = entry.get("binding") if isinstance(entry, dict) else None
            scope = binding.get("scope") if isinstance(binding, dict) else None
            if isinstance(scope, dict):
                for key in ("implementation_files", "test_files", "delete_files"):
                    items = scope.get(key)
                    if isinstance(items, list):
                        raw.extend(items)
    return _normalize_paths(raw)


def _extract_state(state, *, source_prefix=""):
    if not isinstance(state, dict) or state.get("stage") != "COMPLETED" or "attempt" in state:
        return []
    if state.get("lesson_context") == []:
        return []
    task_id = state.get("task_id")
    if not isinstance(task_id, str) or not TASK_KEY.fullmatch(task_id):
        return []
    source = f"{source_prefix}:{task_id}" if source_prefix else task_id
    if not SOURCE_KEY.fullmatch(source):
        return []
    base_paths = _task_scope_paths(state)
    at = _state_timestamp(state)
    paths_by_code = {}

    def add(code, extra=()):
        if code not in TIPS:
            return
        merged = _normalize_paths([*extra, *paths_by_code.get(code, ()), *base_paths])
        if merged:
            paths_by_code[code] = merged

    history = state.get("correction_history")
    if isinstance(history, list):
        for entry in history:
            if not isinstance(entry, dict):
                continue
            round_paths = []
            changed = entry.get("changed_files")
            if isinstance(changed, dict):
                for group in ("production", "test", "other"):
                    items = changed.get(group)
                    if isinstance(items, list):
                        round_paths.extend(items)
            compiler_test = _clean_path(entry.get("compiler_test"))
            if compiler_test:
                add("syntax", [compiler_test, *round_paths])
            rcode = entry.get("reason_code")
            if rcode in ("syntax", "green_failure", "review_finding"):
                add(rcode, ([compiler_test] if compiler_test else []) + round_paths)
            older = entry.get("earlier_reason_counts")
            if isinstance(older, dict):
                for ocode, count in older.items():
                    if ocode in ("syntax", "green_failure", "review_finding") and type(count) is int and count > 0:
                        add(ocode)
            if isinstance(entry.get("earlier_reviews"), list) and entry["earlier_reviews"]:
                add("review_finding")

    if type(state.get("review_corrections")) is int and state["review_corrections"] > 0:
        add("review_finding")

    registry = state.get("finding_registry")
    if isinstance(registry, dict):
        for phase in ("plan", "final"):
            phase_map = registry.get(phase)
            if not isinstance(phase_map, dict):
                continue
            for rname, slot in phase_map.items():
                entries = slot.get("entries") if isinstance(slot, dict) else None
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    if (rname == "security_reviewer" and item.get("severity") == "blocking"
                            or item.get("security") is True):
                        edits = item.get("edits") if isinstance(item.get("edits"), list) else ()
                        add("security_finding", edits)

    if type(state.get("red_corrections")) is int and state["red_corrections"] > 0:
        add("red_correction")

    if type(state.get("plan_revisions")) is int and state["plan_revisions"] > 0:
        add("plan_revision")

    extensions = state.get("scope_extensions")
    if isinstance(extensions, list) and extensions:
        ext_paths = []
        for ext in extensions:
            if not isinstance(ext, dict):
                continue
            req = ext.get("request")
            for group in (req.get("entries") if isinstance(req, dict) else None, ext.get("automatic")):
                if isinstance(group, list):
                    ext_paths.extend(item.get("path") for item in group if isinstance(item, dict))
        add("outside_scope", ext_paths)

    approvals = state.get("approvals")
    final_app = approvals.get("final") if isinstance(approvals, dict) else None
    external_exc = isinstance(final_app, dict) and final_app.get("exception") == "external_evidence"
    events = state.get("events")
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, dict):
                continue
            if event.get("to") not in ("BLOCKED", "FAILED") or event.get("from") == event.get("to"):
                continue
            reason = stop_reason(event)
            if reason == "review_evidence" and external_exc:
                continue
            mapped = _STOP_CODES.get(reason)
            if mapped:
                add(mapped)

    continuations = state.get("auto_continuations")
    if isinstance(continuations, dict):
        reasons = state.get("refinement_retry_codes")
        for ckey in continuations:
            if not isinstance(ckey, str):
                continue
            if ckey.startswith("refine_validation:"):
                # Older actions record the budget decision alone. They cannot identify the defect.
                code = reasons.get(ckey) if isinstance(reasons, dict) else None
                if code in REFINEMENT_RETRY_CODES:
                    add(code)
            elif ckey.startswith("invalid_answer:"):
                add("invalid_model_answer")
            elif ckey.startswith("writer_no_changes:"):
                add("writer_no_changes")
            elif ckey == "green_new_test_missing_evidence":
                add("missing_evidence")
            elif ckey == "targeted_green":
                add("green_failure")

    return [{"source": source, "code": code, "paths": paths_by_code[code], "at": at}
            for code in sorted(paths_by_code)]


def _parse_record(raw):
    if not isinstance(raw, dict) or not set(raw) <= {"source", "code", "paths", "at"}:
        return None
    source, code, paths = raw.get("source"), raw.get("code"), raw.get("paths")
    if not isinstance(source, str) or not SOURCE_KEY.fullmatch(source):
        return None
    if not isinstance(code, str) or code not in TIPS:
        return None
    if not isinstance(paths, list):
        return None
    norm_paths = _normalize_paths(paths)
    if not norm_paths:
        return None
    raw_at = raw.get("at", "")
    if raw_at != "" and not _clean_timestamp(raw_at):
        return None
    return {"source": source, "code": code, "paths": norm_paths, "at": _clean_timestamp(raw_at)}


def _merge_records(existing, incoming):
    by_key = {}
    for item in (*existing, *incoming):
        parsed = _parse_record(item)
        if parsed is None:
            continue
        key = (parsed["source"], parsed["code"])
        if key in by_key:
            prior = by_key[key]
            merged_paths = _normalize_paths([*prior["paths"], *parsed["paths"]])
            if not merged_paths:
                continue
            by_key[key] = {
                "source": parsed["source"],
                "code": parsed["code"],
                "paths": merged_paths,
                "at": max(prior["at"], parsed["at"]),
            }
        else:
            by_key[key] = parsed
    ordered = sorted(by_key.values(), key=lambda r: (r["at"], r["source"], r["code"]))
    return ordered[-MAX_RECORDS:]
