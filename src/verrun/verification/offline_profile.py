"""Private, per-checkout references to the exact build inputs an operator has inspected."""
import json
import os
from pathlib import Path
import re
import stat

from ..kernel import json_sha, require, write_json

INVALID = "Invalid local offline profile. Review it with verrun config sandbox."
CHANGED = "Offline inputs changed. Inspect them and approve again with verrun config sandbox."


def location(project):
    folder = Path.home() / ".local/share/verrun/offline"
    require(folder.is_absolute() and folder.resolve() == folder and not folder.is_relative_to(project), INVALID)
    if folder.exists():
        info = folder.stat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077, INVALID)
    return folder / (json_sha(str(project)) + ".json")


def save(project, sources, digest):
    path = location(project)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json(path, {"checkout": str(project), "inputs": {k: str(v) for k, v in sources.items()}, "digest": digest})


def load(project):
    path = location(project)
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
            and info.st_nlink == 1 and info.st_size < 65536, INVALID)
    record = json.loads(path.read_bytes())
    require(isinstance(record, dict) and record.get("checkout") == str(project)
            and isinstance(record.get("inputs"), dict) and isinstance(record.get("digest"), str)
            and re.fullmatch("[0-9a-f]{64}", record["digest"])
            and all(isinstance(s, str) for s in record["inputs"].values()), INVALID)
    return {k: Path(s) for k, s in record["inputs"].items()}, record["digest"]


def java_major(home):
    release = home / "release"
    if not release.is_file() or release.is_symlink() or release.stat().st_nlink != 1:
        return None
    with release.open("rb") as stream:
        version = re.search(rb'^JAVA_VERSION="(\d+)[."]', stream.read(65536), re.M)
    return int(version[1]) if version else None


def _candidates(tool, variables):
    """Only on explicit setup. Never run host programs or search the checkout or PATH."""
    for key in variables:
        if value := os.environ.get(key):
            if Path(value).is_absolute():
                yield Path(value).resolve()
    base = Path.home() / ".sdkman/candidates" / tool
    if base.is_dir():
        yield (base / "current").resolve()
        if tool == "java":
            for candidate in sorted(base.iterdir()):
                yield candidate.resolve()


def outside(path, project):
    return (path.is_absolute() and path.resolve() == path and path.is_dir()
            and not path.is_relative_to(project) and not project.is_relative_to(path))


def project_cache(project, path):
    return path == project / ".verrun/local/cache/consumers" and path.resolve() == path


def discover(project, versions, cache, builder):
    require(project_cache(project, cache) and cache.is_dir() and any(cache.iterdir()),
            "The project dependency cache is missing, linked or empty. Check the project interactively first.")
    sources = {}
    for major in versions:
        homes = _candidates("java", (f"JAVA_HOME_{major}", "JAVA_HOME"))
        home = next((h for h in homes if outside(h, project) and java_major(h) == major), None)
        require(home, f"Set JAVA_HOME to a trusted JDK {major} outside this project.")
        sources[f"jdk-{major}"] = home
    homes = _candidates(builder.directory, builder.home_variables)
    tool = next((h for h in homes if outside(h, project) and (h / "bin" / builder.launcher).is_file()), None)
    require(tool, f"Set {builder.home_variables[0]} to a trusted {builder.directory} distribution outside this project.")
    return {**sources, builder.directory: tool, "repository": cache}
