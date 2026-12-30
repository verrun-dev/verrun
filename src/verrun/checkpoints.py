"""Engine-owned checkpoint binding and evidence manifest validation.

The workflow collects evidence; this module defines its identity and checks
the saved evidence. Neither a technology adapter nor presentation decides
whether a checkpoint can be reused.
"""
import os
from pathlib import Path

from .core import Blocked, json_sha, require, safe_path, sha
from .verification import skips


def key(stage, parent, candidate, options, runtime, policy, *, accepted=None, suite=None):
    """Bind exactly the inputs of a quality run, including accepted RED and suite."""
    return json_sha([stage, parent, candidate, options, runtime, policy,
                     *([accepted] if accepted else []), *([suite] if suite else [])])


def evidence_manifest(root, directory):
    """All regular files in precisely one evidence directory, without links."""
    require(directory.is_dir() and not directory.is_symlink(),
            "Verification evidence directory is missing or linked")

    def raise_error(error):
        raise error

    files = {}
    try:
        for current, folders, names in os.walk(directory, onerror=raise_error):
            for name in folders:
                require(not (Path(current) / name).is_symlink(),
                        "Linked verification evidence")
            for name in names:
                path = Path(current) / name
                require(not path.is_symlink(), "Linked verification evidence")
                require(path.is_file(), "Verification evidence is not a regular file")
                relative = path.relative_to(root).as_posix()
                files[relative] = sha(safe_path(root, relative).read_bytes())
    except OSError as error:
        raise Blocked("Could not read verification evidence") from error
    return files


def current(checkpoint, policy):
    """A missing or stale policy cannot supply cached results."""
    return isinstance(checkpoint, dict) and checkpoint.get("policy_hash") == policy and bool(policy)


def reusable(checkpoint, stage):
    """An unavailable optional tool can be explained in a live review, never replayed."""
    records = checkpoint.get("records")
    if not isinstance(records, list) or not records or not all(isinstance(r, dict) for r in records):
        return False
    if stage == "preview":
        return all(r.get("outcome") in ("passed", "failed") and not r.get("no_report") for r in records)
    return stage in {"red", "green"} and all(
        r.get("passed") is True and not r.get("missing") and not r.get("reason") for r in records)


def checked_records(root, checkpoint, parent, policy, *, stage=None, candidate=None,
                    complete=False, passing=False, allow_skipped=False):
    """Validate bindings, one run identity, and the entire saved file manifest.

    Tests-first results may legitimately contain failed tests. A complete
    checkpoint for independent re-verification must instead be passing.
    """
    require(isinstance(checkpoint, dict) and checkpoint.get("baseline_commit") == parent,
            "Cached verification evidence belongs to another baseline parent")
    require(current(checkpoint, policy), "Cached verification evidence belongs to another policy")
    records = checkpoint.get("records")
    require(isinstance(records, list) and records and all(isinstance(item, dict) for item in records),
            "No complete verification checkpoint")
    fingerprint, folder = records[0].get("candidate"), records[0].get("evidence")
    require(isinstance(fingerprint, str) and fingerprint and isinstance(folder, str) and folder
            and "/" not in folder and "\\" not in folder
            and (stage is None or folder.startswith(stage + "-evidence-"))
            and (candidate is None or candidate == fingerprint)
            and all((record.get("candidate"), record.get("evidence")) == (fingerprint, folder)
                    for record in records), "Inconsistent verification checkpoint")
    if passing:
        require(stage in {"red", "green"} and reusable(checkpoint, stage),
                "No complete passing verification checkpoint")
    if stage == "green" and (passing or all(r.get("passed") is True for r in records)):
        require(all(skips.consistent(r, allow_skipped=allow_skipped) for r in records),
                "GREEN checkpoint contradicts its test outcomes")
        if any(r.get("skipped") for r in records):
            require(any(r.get("baseline_inventory") for r in records),
                    "Skipped tests require a verified baseline inventory")
    if passing and stage == "red":
        require(not any(r.get("skipped") for r in records), "RED cannot include skipped tests")
    manifest = checkpoint.get("evidence")
    require(isinstance(manifest, dict), "Verification evidence manifest is incomplete")
    found = evidence_manifest(root, safe_path(root, folder))
    require(not complete or found, "Verification evidence manifest is incomplete")
    require(set(found) == set(manifest), "Verification evidence manifest is incomplete")
    require(found == manifest, "Cached verification evidence differs")
    return records
