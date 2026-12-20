"""Local evidence of a passing run on unchanged source. A miss always requires a fresh run."""
from collections import Counter
import json
from pathlib import Path
import re
import stat
import tempfile

from . import checkpoints, prompts, rules
from .core import POLICY_DOCUMENTS, Blocked, json_sha, profile, project_document, require, safe_path, sha
from .evidence.inventory import MethodId
from .providers import redact


EVIDENCE_VERSION = 1
MISS = (Blocked, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError)


def policy_digest(root, cfg):
    """The policy shared by source checks and tasks. The key binds quality and the actual check list separately."""
    names = {*POLICY_DOCUMENTS, *(profile(cfg, role)["instructions"] for role in cfg["roles"])}
    documents = dict(project_document(root, name) for name in names)
    return json_sha([rules.guarded_sources(), prompts.prompt_hashes(),
                     {name: sha(path.read_bytes()) for name, path in documents.items()},
                     cfg["budget"], cfg["workspace"], cfg["classification"],
                     {key: cfg["verrun"][key] for key in ("require_human_approval", "max_correction_iterations")}])


def runtime_valid(runtime):
    """Quality.runtime_identity returns program paths and timestamps, plus homes, versions and timestamps."""
    if not isinstance(runtime, list) or len(runtime) != 2 or not all(isinstance(group, dict) for group in runtime):
        return False
    return any(runtime) and all(
        isinstance(item, list) and len(item) == size and type(item[-1]) is int
        and all(isinstance(value, str) and value for value in item[:-1])
        for group, size in zip(runtime, (2, 3)) for item in group.values())


def key(baseline, options, runtime, policy, checks):
    if not runtime_valid(runtime) or not policy or not baseline.get("commit") or not baseline.get("fingerprint"):
        return None
    return json_sha([baseline["commit"], baseline["fingerprint"], options, runtime, policy, checks, EVIDENCE_VERSION])


def _entry(cache, key):
    require(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "Missing baseline key")
    # Include the local directory and its ancestors. System aliases such as /var and /tmp on macOS
    # may occur above the project in paths from tempfile.
    path = cache.absolute() / key
    require(".." not in path.parts, "Invalid baseline cache path")
    for parent in (*reversed(path.parents), path):
        if len(parent.parts) > 2:
            require(not parent.is_symlink(), "Linked baseline cache")
    return path


def _regular(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Linked or irregular baseline evidence")


def _manifest(directory):
    """The checkpoint manifest covers file contents. Also reject hard links and unrecorded empty folders."""
    require(stat.S_ISDIR(directory.lstat().st_mode), "Linked baseline folder")
    names = set()
    for path in directory.rglob("*"):
        if stat.S_ISDIR(path.lstat().st_mode):
            require(any(path.iterdir()), "Empty baseline folder")
        else:
            _regular(path)
            names.add(path.relative_to(directory).as_posix())
    files = checkpoints.evidence_manifest(directory, directory)
    require(files and set(files) == names, "Missing or unexpected baseline file")
    return files


def _copy(source, destination, manifest):
    destination.mkdir(mode=0o700)
    for name, digest in manifest.items():
        path = safe_path(source, name)
        _regular(path)
        data = path.read_bytes()
        require(sha(data) == digest, "Baseline evidence changed")
        target = safe_path(destination, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(data)
    require(_manifest(destination) == manifest, "Incomplete baseline copy")


def _inventory(groups):
    """Restore exact logical identities, including module and parameter multiplicity, without parsing redacted XML."""
    require(isinstance(groups, dict) and groups, "Missing inventory")
    result = {}
    for name, rows in groups.items():
        require(isinstance(name, str) and name and isinstance(rows, list) and rows, "Invalid inventory group")
        known = result[name] = Counter()
        for row in rows:
            require(isinstance(row, list) and len(row) == 4 and all(isinstance(v, str) for v in row[:3])
                    and row[1] and row[2] and type(row[3]) is int and row[3] > 0, "Invalid method count")
            identity = MethodId(*row[:3])
            require(identity not in known, "Repeated method count")
            known[identity] = row[3]
    return result


def _metadata(key, manifest, groups):
    content = {"key": key, "version": EVIDENCE_VERSION, "files": manifest, "inventory": groups}
    text = json.dumps({**content, "sha256": json_sha(content)}, sort_keys=True, ensure_ascii=False)
    require(redact(text) == text, "Credential-shaped baseline identity")
    return text.encode()


def restore(cache, key, evidence):
    """Publish an independent, fully checked copy or leave the requested destination absent."""
    try:
        entry = _entry(cache, key)
        require(not evidence.exists() and not evidence.is_symlink(), "Baseline destination already exists")
        require({p.name for p in entry.iterdir()} == {"metadata.json", "evidence"}, "Unexpected cache layout")
        metadata = entry / "metadata.json"
        _regular(metadata)
        raw = metadata.read_bytes()
        groups = json.loads(raw)["inventory"]
        manifest = _manifest(entry / "evidence")
        require(raw == _metadata(key, manifest, groups), "Stale baseline metadata or evidence")
        known = _inventory(groups)
        with tempfile.TemporaryDirectory(dir=evidence.parent) as directory:
            copy = Path(directory) / "evidence"
            _copy(entry / "evidence", copy, manifest)
            copy.rename(evidence)
        return known
    except MISS:
        return None


def store(cache, key, evidence, inventories):
    """Best effort after a complete passing baseline. Never overwrite an entry or expose a partial one."""
    try:
        entry = _entry(cache, key)
        if entry.exists():
            return
        groups = {name: [[item.module, item.owner, item.method, count] for item, count in sorted(known.items())]
                  for name, known in inventories.items()}
        _inventory(groups)
        manifest = _manifest(evidence)
        metadata = _metadata(key, manifest, groups)
        entry.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=entry.parent) as directory:
            pending = Path(directory) / "entry"
            pending.mkdir(mode=0o700)
            _copy(evidence, pending / "evidence", manifest)
            (pending / "metadata.json").write_bytes(metadata)
            pending.rename(entry)
    except MISS:
        return
