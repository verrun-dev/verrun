"""Safe repository paths and atomic file writes."""
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

from .errors import require


def environment_path(name):
    """Environment files and directories stay private even under a selected module prefix."""
    folded = name.casefold()
    return folded.startswith(".env") or "/.env" in folded


def relative_path(value):
    require(isinstance(value, str) and value and "\\" not in value, "Invalid repository path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and str(path) == value
            and not environment_path(value)
            and all(part not in {".", "..", ".git"} for part in path.parts), f"Invalid repository path: {value!r}")
    return path


def safe_path(root, name):
    current = root
    for part in relative_path(name).parts:
        current = current / part
        require(not current.is_symlink(), f"Symlink is outside Verrun scope: {name}")
    return current


def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as sink:
        temp = Path(sink.name)
        try:
            os.fchmod(sink.fileno(), mode)
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())
