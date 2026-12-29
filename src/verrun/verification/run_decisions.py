"""Decide which controls apply without opening a workspace, running commands or updating a task."""
from .. import baseline_cache, checkpoints, integration_failure
from ..kernel import require, sha


def may_replay(checkpoint, stage, policy, *, engine, runtime):
    """A replay still requires a matching key and a full check of the saved files."""
    return (checkpoints.current(checkpoint, policy) and checkpoints.reusable(checkpoint, stage)
            and (stage != "green" or not engine or baseline_cache.runtime_valid(runtime)))


def needs_inventory(records, inventories):
    """A full comparison or confirmation that an early compilation error is new."""
    return bool(records and ((all(row["passed"] for row in records) and inventories)
                             or integration_failure.needs_compile_baseline(records)))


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
