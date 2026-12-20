"""Cumulative repository lessons stored in Git (.verrun/lessons.toml).

Lessons are validated with the same single-line, credential-free rules as review learning candidates,
bounded to a fixed number of active entries, and selected deterministically per role and path within
a strict byte budget. Unused entries are flagged for retirement so the active list stays compact.
"""
import json
from pathlib import Path
import re
import tomllib

from .core import Blocked, STAGE_ROLES, atomic_write, relative_path, require, safe_path
from .providers import redact
from .rules import validate_learning

LESSONS_PATH = ".verrun/lessons.toml"
SCHEMA_VERSION = 1
MAX_ACTIVE_LESSONS = 40
STALE_TASK_WINDOW = 30
STATUSES = ("active", "retired")
LESSON_ID = re.compile(r"L\d{3,}")
TASK_ID = re.compile(r"[FR](\d{3,})")
ENTRY_KEYS = {"id", "task_id", "title", "rule", "roles", "paths", "status", "created_task", "last_used_task", "uses"}
VALID_ROLES = frozenset(STAGE_ROLES)


def task_number(task_id):
    """Numeric sequence of a task ID such as F042 or R007."""
    require(isinstance(task_id, str), f"Invalid task ID: {task_id!r}")
    match = TASK_ID.fullmatch(task_id)
    require(match is not None, f"Invalid task ID: {task_id!r}")
    return int(match.group(1))


def _validate_path(path):
    require(isinstance(path, str) and bool(path) and path.isprintable() and redact(path) == path,
            f"Invalid lesson path: {path!r}")
    require(not path.endswith("//"), f"Invalid lesson path: {path!r}")
    cleaned = path.removesuffix("/")
    relative_path(cleaned)
    require(cleaned != ".", f"Invalid lesson path: {path!r}")
    return path


def validate_lesson(entry):
    """Validate one lesson record and return a normalised copy."""
    require(isinstance(entry, dict) and set(entry) == ENTRY_KEYS,
            "Lesson must have exactly id, task_id, title, rule, roles, paths, status, created_task, last_used_task, uses")
    lesson_id = entry["id"]
    require(isinstance(lesson_id, str) and LESSON_ID.fullmatch(lesson_id), f"Invalid lesson ID: {lesson_id!r}")
    task_id = entry["task_id"]
    task_number(task_id)
    checked = validate_learning([{"title": entry["title"], "rule": entry["rule"]}])[0]
    roles = entry["roles"]
    require(isinstance(roles, list) and roles and all(isinstance(role, str) and role in VALID_ROLES for role in roles)
            and len(set(roles)) == len(roles),
            f"Lesson {lesson_id}: roles must be a non-empty list of unique known roles")
    paths = entry["paths"]
    require(isinstance(paths, list) and all(isinstance(path, str) for path in paths) and len(set(paths)) == len(paths),
            f"Lesson {lesson_id}: paths must be a list of unique repository paths")
    norm_paths = [_validate_path(path) for path in paths]
    status = entry["status"]
    require(isinstance(status, str) and status in STATUSES,
            f"Lesson {lesson_id}: status must be active or retired")
    created = entry["created_task"]
    last_used = entry["last_used_task"]
    uses = entry["uses"]
    require(type(created) is int and created >= 0, f"Lesson {lesson_id}: invalid created_task")
    require(type(last_used) is int and last_used >= created, f"Lesson {lesson_id}: invalid last_used_task")
    require(type(uses) is int and uses >= 0, f"Lesson {lesson_id}: invalid uses")
    return {
        "id": lesson_id,
        "task_id": task_id,
        "title": checked["title"],
        "rule": checked["rule"],
        "roles": list(roles),
        "paths": norm_paths,
        "status": status,
        "created_task": created,
        "last_used_task": last_used,
        "uses": uses,
    }


def _validate_collection(lessons):
    require(isinstance(lessons, list), "Lessons must be a list")
    validated, seen_ids, seen_active = [], set(), set()
    active_count = 0
    for item in lessons:
        entry = validate_lesson(item)
        require(entry["id"] not in seen_ids, f"Duplicate lesson ID: {entry['id']}")
        seen_ids.add(entry["id"])
        if entry["status"] == "active":
            key = (entry["title"].casefold(), entry["rule"].casefold())
            require(key not in seen_active, f"Duplicate active lesson: {entry['title']}")
            seen_active.add(key)
            active_count += 1
        validated.append(entry)
    require(active_count <= MAX_ACTIVE_LESSONS,
            f"Too many active lessons ({active_count}; limit {MAX_ACTIVE_LESSONS}). Retire unused lessons first")
    return validated


def load_lessons(root):
    """Read and validate .verrun/lessons.toml from root. Returns [] if the file does not exist."""
    path = safe_path(Path(root), LESSONS_PATH)
    if not path.is_file():
        return []
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Blocked(f"Invalid {LESSONS_PATH}: {error}") from error
    require(isinstance(document, dict) and set(document) <= {"schema_version", "lessons"},
            f"Invalid {LESSONS_PATH}: expected schema_version and lessons")
    require(document.get("schema_version") == SCHEMA_VERSION,
            f"Unsupported {LESSONS_PATH} schema_version: {document.get('schema_version')!r}")
    return _validate_collection(document.get("lessons", []))


def format_lessons_toml(lessons):
    """Render validated lessons deterministically as TOML 1.0."""
    validated = _validate_collection(lessons)
    lines = [
        "# Repository lessons learned from completed tasks. Commit this file.",
        f"schema_version = {SCHEMA_VERSION}",
    ]
    for entry in sorted(validated, key=lambda item: item["id"]):
        lines.extend([
            "",
            "[[lessons]]",
            f"id = {json.dumps(entry['id'])}",
            f"task_id = {json.dumps(entry['task_id'])}",
            f"title = {json.dumps(entry['title'])}",
            f"rule = {json.dumps(entry['rule'])}",
            f"roles = [{', '.join(json.dumps(role) for role in entry['roles'])}]",
            f"paths = [{', '.join(json.dumps(path) for path in entry['paths'])}]",
            f"status = {json.dumps(entry['status'])}",
            f"created_task = {entry['created_task']}",
            f"last_used_task = {entry['last_used_task']}",
            f"uses = {entry['uses']}",
        ])
    return "\n".join(lines) + "\n"


def save_lessons(root, lessons):
    """Validate and atomically write .verrun/lessons.toml."""
    content = format_lessons_toml(lessons)
    path = safe_path(Path(root), LESSONS_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, content.encode("utf-8"))
    return path


def _next_id(lessons):
    numbers = [int(entry["id"][1:]) for entry in lessons]
    return f"L{max(numbers, default=0) + 1:03d}"


def record_lesson(root, *, task_id, title, rule, roles, paths=(), draft=None):
    """Append a new lesson. With a draft, stage it in memory for the owner's review before a single save."""
    lessons = load_lessons(root) if draft is None else draft
    number = task_number(task_id)
    entry = validate_lesson({
        "id": _next_id(lessons),
        "task_id": task_id,
        "title": title,
        "rule": rule,
        "roles": list(roles),
        "paths": list(paths),
        "status": "active",
        "created_task": number,
        "last_used_task": number,
        "uses": 0,
    })
    _validate_collection([*lessons, entry])
    lessons.append(entry)
    if draft is None:
        save_lessons(root, lessons)
    return entry


def _path_rank(lesson_paths, target_paths):
    if not target_paths:
        return 0 if not lesson_paths else 1
    if not lesson_paths:
        return 2
    for pattern in lesson_paths:
        for target in target_paths:
            if pattern.endswith("/"):
                if target.startswith(pattern):
                    return 0
            elif target == pattern:
                return 0
    tops = {target.split("/", 1)[0] for target in target_paths if "/" in target}
    if tops and any(pattern.split("/", 1)[0] in tops for pattern in lesson_paths if "/" in pattern):
        return 1
    return None


def select_lessons(lessons, *, role, paths=(), max_items=5, max_bytes=1024):
    """Select active lessons for one role and path set within item and UTF-8 byte limits.

    Returns (selected_entries, rendered_text).
    """
    require(role in VALID_ROLES, f"Unknown role: {role!r}")
    require(type(max_items) is int and max_items >= 0, "max_items must be a non-negative integer")
    require(type(max_bytes) is int and max_bytes >= 0, "max_bytes must be a non-negative integer")
    targets = tuple(paths)
    ranked = []
    for entry in lessons:
        if entry["status"] != "active" or role not in entry["roles"]:
            continue
        rank = _path_rank(entry["paths"], targets)
        if rank is None:
            continue
        ranked.append((rank, -entry["last_used_task"], entry["id"], entry))
    ranked.sort(key=lambda item: item[:3])
    chosen, lines, used_bytes = [], [], 0
    for _, _, _, entry in ranked:
        if len(chosen) >= max_items:
            break
        line = f"- [{entry['id']}] {entry['title']}: {entry['rule']}"
        added = len(line.encode("utf-8")) + (1 if lines else 0)
        if used_bytes + added > max_bytes:
            continue
        chosen.append(entry)
        lines.append(line)
        used_bytes += added
    return chosen, "\n".join(lines)


def mark_lessons_used(lessons, used_ids, *, task_id):
    """Return a copy of lessons with last_used_task and uses incremented for used active IDs."""
    number = task_number(task_id)
    wanted = set(used_ids)
    updated = []
    for entry in lessons:
        if entry["id"] in wanted and entry["status"] == "active":
            updated.append({
                **entry,
                "last_used_task": max(entry["last_used_task"], number),
                "uses": entry["uses"] + 1,
            })
        else:
            updated.append(dict(entry))
    return updated


def stale_lessons(lessons, *, current_task, window=STALE_TASK_WINDOW):
    """Active lessons that have not been used for at least `window` tasks."""
    require(type(window) is int and window >= 1, "window must be a positive integer")
    current = task_number(current_task)
    return [entry for entry in lessons
            if entry["status"] == "active" and current - entry["last_used_task"] >= window]


def retire_lesson(root, lesson_id, *, draft=None):
    """Retire a lesson without deleting its history. A draft defers the write until the owner confirms."""
    lessons = load_lessons(root) if draft is None else draft
    for index, entry in enumerate(lessons):
        if entry["id"] == lesson_id:
            retired = {**entry, "status": "retired"}
            lessons[index] = retired
            if draft is None:
                save_lessons(root, lessons)
            return retired
    raise Blocked(f"Unknown lesson ID: {lesson_id}")
