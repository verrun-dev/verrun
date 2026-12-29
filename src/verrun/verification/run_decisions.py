"""Decide which controls apply without opening a workspace, running commands or updating a task."""
from collections.abc import Callable
from dataclasses import dataclass

from .. import baseline_cache, checkpoints, integration_failure
from ..kernel import require, sha


def may_replay(checkpoint, stage, policy, *, engine, runtime):
    """A replay still requires a matching key and a full check of the saved files."""
    return (checkpoints.current(checkpoint, policy) and checkpoints.reusable(checkpoint, stage)
            and (stage != "green" or not engine or baseline_cache.runtime_valid(runtime)))


@dataclass(frozen=True, kw_only=True)
class ProofRequirement:
    """Check the task's obligation lazily, only if no part of the proof was saved."""
    required: Callable[[], object]
    file: str | None = None
    field: str | None = None


def needs_new_build(checkpoint, proofs):
    """Only an intact, older checkpoint may be rebuilt. Partial proofs go to normal validation."""
    files = {name.partition("/")[2] for name in checkpoint["evidence"]}
    fields = {key for record in checkpoint["records"] for key in record.get("baseline_inventory", {})}
    return any(proof.file not in files and proof.field not in fields and proof.required() for proof in proofs)


def needs_inventory(records, inventories):
    """A full comparison or confirmation that a candidate failure is new."""
    return bool(records and ((all(row["passed"] for row in records) and inventories)
                             or integration_failure.needs_compile_baseline(records)
                             or any(row.get("test_failure") for row in records)))


def compile_sources(implementation_files, edits, manifest, *, green, integration, check_count):
    """Only changes inside the mandate can explain a failure of one combined build."""
    if not green or not integration or integration.skip_override or check_count != 1:
        return frozenset()
    return frozenset(path for path in implementation_files if edits.get(path)
                     and sha(edits[path].encode()) != manifest.get(path, {}).get("sha256"))


def keep_for_review(records, stage, *, engine):
    """A passing build with an unavailable optional tool can be reviewed but never replayed."""
    return (checkpoints.reusable({"records": records}, stage)
            or bool(engine and stage == "green" and records and all(r["passed"] is True for r in records)))


def needs_negative_red(stage, accepted, records, *, engine):
    """Replay the accepted failing tests on baseline code only after a passing full build."""
    if stage != "green" or not engine or not accepted:
        return False
    require(records, "MISSING_EVIDENCE: no build records for the negative RED control")
    return all(r["passed"] for r in records)
