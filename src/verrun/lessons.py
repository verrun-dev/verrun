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


SHOWN_ID = re.compile(r"L[0-9]{3,6}")  # an ID of the file that can be repeated in a message
SAFE_REASON = re.compile(r"Lesson L\d{3,}: (?:roles must be a non-empty list of unique known roles|"
                         r"paths must be a list of unique repository paths|status must be active or retired|"
                         r"invalid (?:created_task|last_used_task|uses))")


def locate_invalid(root):
    """Where the reader stops, in words that hold nothing from the file but a short well-formed lesson ID.

    A message of the reader can repeat a value of the file, and the file is untrusted. The entry number, a
    lesson ID of the right shape and the fixed wording of a check can be shown. The checks are made in the
    order of the reader, so the place named is the one it stopped at. Returns "" when nothing more can be
    said, or when the file is valid.
    """
    try:
        document = tomllib.loads(safe_path(Path(root), LESSONS_PATH).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        return f"It is not valid TOML near line {error.lineno}." if getattr(error, "lineno", None) else \
            "It is not valid TOML."
    except (Blocked, OSError, UnicodeDecodeError):
        return ""
    if not set(document) <= {"schema_version", "lessons"}:
        return "It holds another key than schema_version and lessons."
    if document.get("schema_version") != SCHEMA_VERSION:
        return f"Its schema_version is not {SCHEMA_VERSION}."
    entries = document.get("lessons", [])
    if not isinstance(entries, list):
        return "lessons is not a list of [[lessons]] tables."
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            return f"Entry {number} is not a table."
        try:
            validate_lesson(entry)
        except (Blocked, TypeError, ValueError) as error:
            name = entry.get("id")
            which = f"Entry {number}" + (f" ({name})" if isinstance(name, str) and SHOWN_ID.fullmatch(name) else "")
            if set(entry) != ENTRY_KEYS:
                return f"{which} has a missing or unknown key."
            reason = SAFE_REASON.fullmatch(str(error))
            return f"{which}: {reason.group(0).split(': ', 1)[1]}." if reason else \
                f"{which} has an invalid ID, title, rule, task ID or path."
    try:
        _validate_collection(entries)
    except (Blocked, TypeError, ValueError) as error:
        for start, said in (("Duplicate lesson ID", "Two entries have the same ID."),
                            ("Duplicate active lesson", "Two active entries have the same title and rule."),
                            ("Too many active lessons", f"It has more than {MAX_ACTIVE_LESSONS} active lessons.")):
            if str(error).startswith(start):
                return said
    return ""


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


def covers(pattern, target):
    """Whether a lesson path covers a target: the same file, or a folder above it, with or without the slash."""
    return target == pattern or target.startswith(pattern if pattern.endswith("/") else pattern + "/")



def _path_rank(lesson_paths, target_paths, lead_paths=(), *, file_rules=None):
    """0 for a lesson about a target, 1 for one about a lead, 2 for a nearby file, 3 for a lesson
    without paths, None for a lesson about another part of the repository."""
    if not target_paths and not lead_paths:
        return 0 if not lesson_paths else 2
    if not lesson_paths:
        return 3
    for rank, targets in ((0, target_paths), (1, lead_paths)):
        if any(covers(pattern, target) for pattern in lesson_paths for target in targets):
            return rank
    for target in (*target_paths, *lead_paths):
        if "/" not in target:
            continue
        # Sharing a source or test root alone says little about two files. Directory rules
        # covering the target or a discovery lead have already matched above.
        if file_rules and file_rules.category(target) in {"production", "test"}:
            folder = target.rpartition("/")[0]
            if any(file_rules.is_source(path) and path.rpartition("/")[0] == folder for path in lesson_paths):
                return 2
        elif any(path.startswith(target.split("/", 1)[0] + "/") for path in lesson_paths):
            return 2
    return None


def _nearness(lesson_paths, target_paths):
    """The most folders a lesson path shares with a target, counted from the root."""
    best = 0
    for pattern in lesson_paths:
        folders = pattern.removesuffix("/").split("/")
        folders = folders if pattern.endswith("/") else folders[:-1]
        for target in target_paths:
            there, count = target.split("/")[:-1], 0
            while count < min(len(folders), len(there)) and folders[count] == there[count]:
                count += 1
            best = max(best, count)
    return best


def missing_lessons(lessons, existing):
    """Active lessons that name files and of which none is left in `existing`, the listed source paths."""
    folders = {path[:index + 1] for path in existing for index, char in enumerate(path) if char == "/"}
    return [entry for entry in lessons if entry["status"] == "active" and entry["paths"]
            and not any(path in existing or path.removesuffix("/") + "/" in folders for path in entry["paths"])]


def select_lessons(lessons, *, role, paths=(), leads=(), existing=None, file_rules=None, max_items=5, max_bytes=1024):
    """Select active lessons for one role and path set within item and UTF-8 byte limits.

    `paths` are the files a task is about, `leads` files it may be about: a lesson about a lead comes after
    every lesson about a path. Configured production and test paths use files in the same folder as
    neighbours. Other paths share a top folder, nearest first. With `existing`, a lesson of which no file is
    left is selected only when the task is about one of its paths, as when the task adds the file again.
    Break ties by the number of distinct targets and leads covered, then by recency and ID.
    Returns (selected_entries, rendered_text).
    """
    chosen, text, _ = _select_with_fit(lessons, role=role, paths=paths, leads=leads, existing=existing,
                                       file_rules=file_rules, max_items=max_items, max_bytes=max_bytes)
    return chosen, text


def _select_with_fit(lessons, *, role, paths=(), leads=(), existing=None, file_rules=None, max_items=5, max_bytes=1024):
    """Also return direct matches that lost their place to the item or byte limit."""
    require(role in VALID_ROLES, f"Unknown role: {role!r}")
    require(type(max_items) is int and max_items >= 0, "max_items must be a non-negative integer")
    require(type(max_bytes) is int and max_bytes >= 0, "max_bytes must be a non-negative integer")
    targets, leads = tuple(paths), tuple(leads)
    files = set(targets).union(leads)
    gone = {entry["id"] for entry in missing_lessons(lessons, existing)} if existing is not None else set()
    ranked = []
    for entry in lessons:
        if entry["status"] != "active" or role not in entry["roles"]:
            continue
        rank = _path_rank(entry["paths"], targets, leads, file_rules=file_rules)
        if rank is None or (rank > 1 and entry["id"] in gone):
            continue
        near = _nearness(entry["paths"], (*targets, *leads)) if rank == 2 else 0
        covered = sum(any(covers(pattern, path) for pattern in entry["paths"]) for path in files) if rank < 2 else 0
        ranked.append((rank, -near, -covered, -entry["last_used_task"], entry["id"], entry))
    ranked.sort(key=lambda item: item[:-1])
    chosen, lines, fit, used_bytes = [], [], [], 0
    for rank, *_, entry in ranked:
        line = f"- [{entry['id']}] {entry['title']}: {entry['rule']}"
        added = len(line.encode("utf-8")) + (1 if lines else 0)
        if len(chosen) >= max_items or used_bytes + added > max_bytes:
            if rank < 2 and entry["paths"]:
                fit.append(entry)
            continue
        chosen.append(entry)
        lines.append(line)
        used_bytes += added
    return chosen, "\n".join(lines), fit


def mark_lessons_used(lessons, used_ids, *, task_id, fit_ids=()):
    """Refresh active matches, counting only lessons shown to a model as uses."""
    number = task_number(task_id)
    shown = set(used_ids)
    wanted = shown.union(fit_ids)
    updated = []
    for entry in lessons:
        if entry["id"] in wanted and entry["status"] == "active":
            updated.append({
                **entry,
                "last_used_task": max(entry["last_used_task"], number),
                "uses": entry["uses"] + int(entry["id"] in shown),
            })
        else:
            updated.append(dict(entry))
    return updated


def stale_lessons(lessons, *, current_task, window=STALE_TASK_WINDOW):
    """Active lessons with no saved use or direct match for at least `window` tasks."""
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
