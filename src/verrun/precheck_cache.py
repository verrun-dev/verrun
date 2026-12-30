"""A source check may cover a future precheck, never an explicit build or a candidate.

The shared inventory cache also serves GREEN comparisons. Keep its key unchanged, and bind the
latest successful readiness record separately to the tools and the exact tests that actually ran.
"""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from . import baseline_cache, readiness
from .build_profiles import precheck_java_versions
from .core import VerrunError, check_programs, identity, json_sha
from .evidence.groups import report_key

MISS = baseline_cache.MISS + (VerrunError, subprocess.SubprocessError)


def _tool(path):
    """Catch replaced executables even when the path and modification time did not change."""
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Missing executable")
    with path.open("rb") as stream:
        return str(path.resolve()), hashlib.file_digest(stream, "sha256").hexdigest()


def inputs(root, cfg, base, quality):
    """Return the inventory key and the stronger, local-only identity needed to skip a precheck."""
    options = cfg["quality"]
    if not base["commit"] or not any(item.get("reports") for item in options["checks"]):
        return None, None
    key = None
    try:
        runtime = quality.runtime_identity(root)
        key = baseline_cache.key(base, options, runtime, baseline_cache.policy_digest(root, cfg), options["checks"])
        if not key or quality.execution.isolated:
            return key, None
        programs, homes = runtime
        # Discovery may encounter the PATH JDK before the required JDKs. Keep all in the key.
        if set(programs) != set(check_programs(options)) or not set(options["java_versions"]).issubset(homes):
            return key, None
        paths = {Path(item[0]) for item in programs.values()} | {Path(j[0]) / "bin/java" for j in homes.values()}
        # Repository-relative launchers already belong to the source fingerprint.
        paths.update(Path(c["argv"][0]) for c in [*options["checks"], *options.get("prepare", [])]
                     if Path(c["argv"][0]).is_absolute())
        return key, json_sha([key, str(root.resolve()), base["untracked"], readiness.setup_digest(cfg),
                              cfg.get("strictness"), cfg["verrun"].get("timeout_seconds"),
                              [_tool(path) for path in sorted(paths)]])
    except MISS:
        return key, None


def proof(stamp, checks, inventories):
    """Bind the complete set of groups, methods and counts, independently of volatile report timestamps."""
    expected = {report_key(c["name"], label) for c in checks for label in c.get("reports", {})}
    if not stamp or not inventories or set(inventories) != expected:
        return None
    return json_sha([stamp, {name: [(m.module, m.owner, m.method, count) for m, count in sorted(group.items())]
                             for name, group in inventories.items()}])


@precheck_java_versions()
def restored(root, cfg, local, quality, record):
    """Never trust the readiness summary by itself. Revalidate both sides of the evidence copy."""
    try:
        base = identity(root, cfg)
        if record["source"] != {name: base[name] for name in ("commit", "fingerprint")}:
            return False
        key, stamp = inputs(root, cfg, base, quality)
        if not stamp:
            return False
        with tempfile.TemporaryDirectory(prefix="verrun-precheck-") as temporary:
            known = baseline_cache.restore(local / "cache/baseline", key, Path(temporary) / "evidence")
            saved = proof(stamp, cfg["quality"]["checks"], known)
        summary = dict(record)
        binding = summary.pop("precheck")
        return bool(saved and binding == json_sha([summary, saved])
                    and inputs(root, cfg, base, quality) == (key, stamp)
                    and identity(root, cfg) == base and readiness.load(root, local)[0] == record)
    except MISS:
        return False
