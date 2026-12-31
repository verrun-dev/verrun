"""What the last verrun check found, kept as a small record that says whether it still holds.

This is a summary for doctor, never evidence of a task or an approval. Only precheck may reuse it,
and only with separate, validated baseline evidence. A damaged or missing file is no record.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from . import __version__
from .verification import skips
from .cli import cli
from .core import VerrunError, identity, json_sha, safe_path

FOLDER, NAME = "check", "readiness.json"
VERSION = 1
SETUP_REASON = "the checks or the Java home changed since"
SOURCE_REASON = "the source changed since"


def location(local):
    return Path(local) / FOLDER / NAME


def moment(when=None):
    return (when or datetime.now(timezone.utc)).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical(value):
    return sorted(value) if isinstance(value, (set, frozenset)) else str(value)


def setup_digest(cfg):
    """One digest over what decides how the checks run: [quality] and [workspace] as loaded, the engine version,
    the skip policy, JAVA_HOME as text and the local jdk_homes. No other variable and no file content."""
    return settings_digest(cfg, engine=__version__)


def settings_digest(cfg, *, engine):
    """Shared encoding. Only the readiness cache requires the exact running release."""
    quality = cfg["quality"]
    setup = {"quality": quality, "workspace": cfg["workspace"], "engine": engine,
             "java_home": os.environ.get("JAVA_HOME"), "jdk_homes": quality.get("jdk_homes") or {}}
    if skips.allowed(cfg):
        setup["allow_skipped_tests"] = True
    return hashlib.sha256(json.dumps(setup, sort_keys=True, default=canonical).encode()).hexdigest()


def reasons_of(item):
    return [{"group": found["label"], "reason": found["problem"]}
            for found in item.get("groups", ()) if found.get("problem")]


def record_of(cfg, base, found, started, ended):
    checks = [{"name": item["name"], "passed": bool(item["passed"]), "exit_code": item.get("exit_code"),
               "reasons": reasons_of(item), **({} if item["ran"] else {"not_run": item["reason"]})}
              for item in found["checks"]]
    return {"version": VERSION, "engine": __version__, "started": started, "ended": ended,
            "source": {"commit": base["commit"], "fingerprint": base["fingerprint"]}, "setup": setup_digest(cfg),
            "passed": bool(found["passed"]), "checks": checks}


def write(local, cfg, base, found, started, ended, *, precheck=None):
    """Replace the record: written beside the old one and moved over it, so a reader sees one or the other."""
    target = location(local)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".readiness-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w") as stream:
            record = record_of(cfg, base, found, started, ended)
            if record["passed"] and precheck:
                record["precheck"] = json_sha([record, precheck])
            json.dump(record, stream, indent=2)
            stream.write("\n")
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return target


def load(root, local):
    """The record as a dict, or the plain reason there is none."""
    try:
        target = safe_path(root, location(local).relative_to(root).as_posix())
        if not target.is_file():
            return None, "no record has been written"
        record = json.loads(target.read_text())
    except (OSError, ValueError, RecursionError, VerrunError):
        return None, "the record is missing, a link or not JSON"
    if not isinstance(record, dict) or record.get("version") != VERSION:
        return None, f"the record is not version {VERSION}"
    if not isinstance(record.get("source"), dict) or not all(
            isinstance(record.get(key), str) for key in ("setup", "ended")) or "passed" not in record:
        return None, "the record is incomplete"
    return record, None


def read(root, cfg, local):
    """("none", why), ("stale", record, reasons) or ("current", record). Never raises for the file."""
    record, why = load(root, local)
    if record is None:
        return ("none", why)
    try:
        now = identity(root, cfg)
    except (subprocess.CalledProcessError, VerrunError, OSError):
        return ("none", "the source could not be read")
    reasons = [text for same, text in ((record["setup"] == setup_digest(cfg), SETUP_REASON),
                                       (record["source"].get("fingerprint") == now["fingerprint"], SOURCE_REASON))
               if not same]
    return ("stale", record, reasons) if reasons else ("current", record)


def ago(ended, now=None):
    try:
        seconds = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(ended)).total_seconds()
    except ValueError:
        return "some time ago"
    minutes = int(max(seconds, 0) // 60)
    return ("less than a minute ago" if minutes < 1 else f"{minutes} min ago" if minutes < 60 else
            f"{minutes // 60} h ago" if minutes < 2880 else f"{minutes // 1440} days ago")


def doctor_line(root, cfg, local, now=None):
    """The one line verrun doctor prints under the build tools, or None where no check is configured."""
    if not cfg["quality"].get("checks"):
        return None
    answer = read(root, cfg, local)
    if answer[0] == "none":
        return f"never run here: {cli()} check"
    if answer[0] == "stale":
        return f"last run on another source or setup: {cli()} check"
    record = answer[1]
    when = ago(record["ended"], now)
    return f"passed on this source, {when}" if record["passed"] else f"failed on this source, {when}: {cli()} check"
