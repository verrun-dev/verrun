"""Read and merge private experience. A failed write must never force a new model call or delivery."""
import json
import os
from pathlib import Path
import re
import stat
import tomllib

from .core import VerrunError, safe_path, write_json
from .experience_signals import MAX_RECORDS, TASK_KEY, _extract_state, _merge_records
from .intake import intake_lock


STORE_PATH = ".verrun/local/experience.json"
SCHEMA_VERSION = 1


MAX_FILE_BYTES = 262_144
MAX_SCANNED_TASKS = 64


FEATURE_KEY = re.compile(r"feature-[0-9a-f]{12}")


def _valid_dir(path):
    try:
        candidate = Path(path)
        return not candidate.is_symlink() and candidate.is_dir()
    except (TypeError, ValueError, OSError):
        return False


def _safe_target(root, rel_path):
    if _valid_dir(root):
        try:
            return safe_path(Path(root), rel_path)
        except (VerrunError, OSError, ValueError):
            pass
    return None


def _read_regular_bytes(path, limit=MAX_FILE_BYTES):
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return None
            raw = stream.read(limit + 1)
        return raw if len(raw) <= limit else None
    except OSError:
        return None


def _read_json(path, limit=MAX_FILE_BYTES):
    raw = _read_regular_bytes(path, limit)
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


def _lessons_enabled(root, cfg=None):
    if isinstance(cfg, dict):
        verrun_cfg = cfg.get("verrun")
        if isinstance(verrun_cfg, dict) and "lessons" in verrun_cfg:
            flag = verrun_cfg["lessons"]
            return flag is True
    if root is None:
        return True
    if not _valid_dir(root):
        return False
    base = Path(root)
    enabled = True
    for rel in (".verrun/verrun.toml", ".verrun/verrun.local.toml"):
        target = _safe_target(base, rel)
        if target is None:
            return False
        try:
            exists = os.path.lexists(target)
        except OSError:
            return False
        if not exists:
            continue
        raw = _read_regular_bytes(target)
        if raw is None:
            return False
        try:
            doc = tomllib.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            return False
        table = doc.get("verrun", {})
        if not isinstance(table, dict):
            return False
        if "lessons" in table:
            flag = table["lessons"]
            if type(flag) is not bool:
                return False
            enabled = flag
    return enabled


def _load_store(root):
    store = _safe_target(root, STORE_PATH)
    if store is None:
        return []
    doc = _read_json(store)
    if doc is None or doc.get("schema_version") != SCHEMA_VERSION:
        return []
    if not set(doc) <= {"schema_version", "records"}:
        return []
    records = doc.get("records")
    if not isinstance(records, list):
        return []
    return _merge_records([], records[:MAX_RECORDS * 2])


def _scan_completed_tasks(root, *, source_prefix="", exclude_task=None):
    local = _safe_target(root, ".verrun/local")
    if local is None or not local.is_dir():
        return []
    try:
        entries = sorted(local.iterdir(), key=lambda p: (len(p.name), p.name), reverse=True)
    except OSError:
        return []
    collected = []
    scanned = 0
    for folder in entries:
        if scanned >= MAX_SCANNED_TASKS:
            break
        name = folder.name
        if not TASK_KEY.fullmatch(name) or name == exclude_task:
            continue
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
        except OSError:
            continue
        scanned += 1
        state = _read_json(folder / "state.json", 4_000_000)
        if state is None:
            continue
        if state.get("task_id") is None:
            state = {**state, "task_id": name}
        if state.get("task_id") != name:
            continue
        collected.extend(_extract_state(state, source_prefix=source_prefix))
    return collected


def _write_store(root, records):
    local = _safe_target(root, ".verrun/local")
    store = _safe_target(root, STORE_PATH)
    if local is None or store is None:
        return []
    with intake_lock(local):
        store = _safe_target(root, STORE_PATH)
        if store is None:
            return []
        if os.path.lexists(store):
            if store.is_symlink():
                return []
            try:
                if not stat.S_ISREG(store.lstat().st_mode):
                    return []
            except OSError:
                return []
        merged = _merge_records(_load_store(root), records)
        if not merged and not os.path.lexists(store):
            return []
        payload = {"schema_version": SCHEMA_VERSION, "records": merged}
        while merged and len(json.dumps(payload, indent=2).encode()) >= MAX_FILE_BYTES:
            merged.pop(0)
        encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        current = _read_regular_bytes(store)
        if current != encoded:
            write_json(store, payload)
        return merged


def remember(root, key, states):
    """Persist fixed error-derived experience from completed feature part states into `root`."""
    try:
        base = Path(root)
        if not _valid_dir(base) or not isinstance(key, str) or not FEATURE_KEY.fullmatch(key):
            return []
        if not isinstance(states, (list, tuple)) or not _lessons_enabled(base):
            return []
        if _safe_target(base, STORE_PATH) is None:
            return []
        incoming = []
        for state in states:
            incoming.extend(_extract_state(state, source_prefix=key))
        if not incoming:
            return _load_store(base)
        return _write_store(base, incoming)
    except (VerrunError, OSError, ValueError, TypeError, KeyError, RecursionError):
        return []


def carry(root, target):
    """Copy validated, bounded experience from `root` (store and completed tasks) into private clone `target`."""
    try:
        src, dst = Path(root), Path(target)
        if not _valid_dir(src) or not _valid_dir(dst) or src.resolve() == dst.resolve():
            return []
        if not _lessons_enabled(src) or not _lessons_enabled(dst):
            return []
        if _safe_target(src, STORE_PATH) is None or _safe_target(dst, STORE_PATH) is None:
            return []
        records = _merge_records(_load_store(src), _scan_completed_tasks(src, source_prefix="origin"))
        if not records:
            return []
        return _write_store(dst, records)
    except (VerrunError, OSError, ValueError, TypeError, KeyError, RecursionError):
        return []


def available(root, task_id):
    """Read prior private parts and normal tasks only at the start of a new task."""
    try:
        return _merge_records(_load_store(root), _scan_completed_tasks(root, exclude_task=task_id))
    except (VerrunError, OSError, ValueError, TypeError, KeyError, RecursionError):
        return []
