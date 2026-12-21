"""Local SARIF finding inventory and handoff to Verrun's normal task workflow."""
import re

from ..core import Blocked, require, safe_path, sha, write_json
from ..intake import intake_lock, register
from ..metrics import read_state, verified_delivery
from . import sarif


def patch_revision(local, entry):
    task = entry.get("task")
    if not task:
        return None
    require(isinstance(task, str) and re.fullmatch(r"F[0-9]{3,}", task), "Invalid linked task")
    path = safe_path(local, task + "/state.json")
    if not path.exists():
        return None
    state = read_state(path)
    commit = state.get("engine_commit")
    revision = commit.get("sha") if isinstance(commit, dict) else None
    if (isinstance(revision, str) and sarif.REVISION.fullmatch(revision)
            and entry["path"] in (state.get("edits") or {}) and verified_delivery(state)):
        return revision
    return None


def summary(key, entry, local):
    revision = patch_revision(local, entry)
    status = "OPEN"
    if entry.get("task"):
        status = "TASK_REGISTERED"
    if revision:
        status = "RESCAN_CONFIRMED" if entry.get("confirmed") == revision else "PATCH_VERIFIED"
    return {"id": key, **entry, "status": status, "patch_commit": revision}


def request(key, entry):
    occurrence = entry.get("occurrence", 1)
    return (f"Remediate finding {key} (occurrence {occurrence})\n"
            f"Inspect {entry['path']} at line {entry['line']}, column {entry['column']}. "
            f"Validate scanner rule {entry['rule']} against the source, repair the underlying issue "
            "if confirmed, and verify the change with a regression test.")


def imported(records, items, local):
    for key, (fields, absent, revision) in items.items():
        entry = records.get(key)
        if absent:
            if entry and revision and patch_revision(local, entry) == revision:
                entry["confirmed"] = revision
            continue
        if entry is None:
            records[key] = fields
            continue
        if entry.get("confirmed") or revision and patch_revision(local, entry) == revision:
            entry["occurrence"] = entry.get("occurrence", 1) + 1
            entry.pop("task", None)
            entry.pop("confirmed", None)
        entry.update(fields)
    require(len(records) <= sarif.MAX_RESULTS, "Finding inventory limit reached")


def run(root, cfg, local, args):
    action = args.finding_action
    items = sarif.read(root, cfg, args.file, args.confirm_rescan) if action == "import" else None
    folder = safe_path(local, "findings")
    with intake_lock(folder):
        path = safe_path(folder, "index.json")
        try:
            records = read_state(path) if path.exists() else {}
            if action == "import":
                imported(records, items, local)
                write_json(path, records)
                return {"unique_observations": len(items), "stored": len(records)}
            if action == "list":
                return [summary(key, entry, local) for key, entry in records.items()]
            key = args.finding
            require(key in records, "Unknown finding ID")
            entry = records[key]
            if action == "plan":
                return {"finding": key, "proposed_task": request(key, entry)}
            if action == "fix" and not entry.get("task"):
                text = request(key, entry)
                task, created = register(root, cfg, text, "security", "P0", [])
                if not created:
                    require(cfg["tasks"][task].get("intake_hash") == sha(text.encode()),
                            "An unrelated task already has the proposed finding title")
                entry["task"] = task
                write_json(path, records)
            return summary(key, entry, local)
        except (OSError, ValueError, RecursionError) as exc:
            raise Blocked("Cannot read or update the finding inventory or its task evidence") from exc
