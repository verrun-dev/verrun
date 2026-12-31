"""Read-only checks before asking the owner to continue a private order."""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import shlex

from .. import __version__, commit, delivery
from ..cli import LOCAL, cli
from ..cli_commands.batch_queue import has_unknown_outcome_on_disk, unresolved_call
from ..core import Blocked, INTERRUPTED, TRANSITIONS, State, require, safe_path
from ..kernel import json_sha
from ..log_safety import diagnostic_line
from ..timing import read_timing
from ..workflow import Workflow


@dataclass(frozen=True)
class Checkpoint:
    """In-process consent for one exact state of one part in one pinned order."""
    root: Path
    pin: str
    task: str
    digest: str
    reason: str

    def matches(self, root, state):
        return (root == self.root and state.data["task_id"] == self.task
                and json_sha(state.data) == self.digest
                and not has_unknown_outcome_on_disk(state.directory, state.data, active=False))


def _checkpoint(batch, key, name, state):
    data = state.data
    stage = data["stage"]
    if stage == "COMPLETED":
        return None
    event = (data.get("events") or [{}])[-1]
    if read_timing(data, None)["activity"] == "working":
        raise Blocked(f"{key} · {name} is running. Check {cli()} status {key} before continuing.")
    unknown = (event.get("code") == "unknown_outcome"
               or has_unknown_outcome_on_disk(state.directory, data, active=False))
    if not unknown and stage not in INTERRUPTED:
        return None
    prior = data.get("resume_stage")
    owner = stage == "PAUSED" and event.get("code") == "owner"
    environment = (stage == "BLOCKED" and event.get("code") == "environment_failure"
                   and prior in {"RED_VERIFICATION", "GREEN_VERIFICATION"})
    if (batch.plan["version"] == 2 and not unknown and (owner or environment)
            and event.get("to") == stage and event.get("from") == prior
            and prior in TRANSITIONS and prior != "COMPLETED"
            and not data.get("stale") and "extra_calls_since" not in data.get("timing", {})):
        reason = "resume the owner-paused checkpoint" if owner else "retry the build after the environment fix"
        return Checkpoint(batch.root, batch.pin, name, json_sha(data), reason)
    reason = ("a model call has an unknown outcome" if unknown else
              diagnostic_line(event.get("note") or stage)[:240])
    launcher = shlex.quote(str(Path.cwd() / "verrun")) if cli() == LOCAL else cli()
    action = f"status {name}"
    hint = "Inspect this part in its private checkout"
    if unknown:
        hint = ("If you agree to use your subscription for this command, review the interrupted call "
                "at a terminal in the private checkout")
        action = f"resume {name} --subscription-only"
    raise Blocked(f"{key} · {name} needs attention: {reason}. No part was restarted. "
                  f"{hint}: (cd {shlex.quote(str(batch.root))} && {launcher} {action})")


def _uncommitted(batch, snapshot):
    """Only offer the first approved part still waiting for its own branch."""
    if batch.plan["version"] != 2 or snapshot["pending"] or not snapshot["remaining"]:
        return None
    name = snapshot["remaining"][0]
    if snapshot["stages"][name] != "COMPLETED" or delivery.ref_exists(batch.root, "refs/heads/" + commit.branch(name)):
        return None
    task = deepcopy(batch.cfg["tasks"][name])
    state = State(safe_path(batch.local, name), task)
    data = state.data
    require("engine_commit" not in data,
            f"The recorded branch for {name} is missing. Restore {commit.branch(name)} at the recorded commit.")
    require(not unresolved_call(state.directory, data), f"{name} has a model call with an unknown outcome")
    require(data.get("baseline", {}).get("commit") == snapshot["base"]
            and delivery.approved_candidate(Workflow(batch.root, batch.cfg, task, state, None, None)),
            f"{name} needs an approved candidate on the previous part before it can be committed")
    return name, json_sha(data)


def preview(batch, key, started):
    # Check even a pending tip or an unfinished part before consent. The normal
    # preview and integration must still prove each delivery and its Git parent.
    for part in batch.parts:
        name = part["id"]
        task = deepcopy(batch.cfg["tasks"].get(name))
        require(task, f"{name} is missing from the saved order")
        state = State(safe_path(batch.local, name), task)
        if "policy_hash" not in state.data:
            continue
        flow = Workflow(batch.root, batch.cfg, task, state, None, None)
        if flow.policy_hash() != state.data["policy_hash"]:
            raise Blocked(
                f"{key} · {name} was checked under different rules. Saved work is unchanged. "
                f"This order started with Verrun {started}. Check {cli()} --version. "
                f"With the engine and settings that checked {name}, run {cli()} feature --resume {key} "
                "from the original checkout. If the rules must change, start a new order for fresh verification.")
    snapshot = batch.preview()
    if missing := _uncommitted(batch, snapshot):
        snapshot["uncommitted"] = missing
    for name in snapshot["remaining"]:
        if snapshot["stages"][name] == "COMPLETED":
            continue
        state = State(safe_path(batch.local, name), batch.cfg["tasks"][name])
        require(state.data["stage"] == snapshot["stages"][name], "Part changed during preview")
        point = _checkpoint(batch, key, name, state)
        if point:
            snapshot["checkpoint"] = point
        break
    return snapshot


def summary(snapshot, started):
    applied = len(snapshot["applied"])
    remaining = snapshot["remaining"]
    if missing := snapshot.get("uncommitted"):
        step = f"review the local commit for approved part {missing[0]} in the private clone"
    elif snapshot["pending"]:
        step = f"recheck the pending commit for {remaining[0]}"
    elif remaining:
        step = f"continue with {remaining[0]}"
    else:
        step = "repeat the integrated checks"
    line = f"{applied} of {applied + len(remaining)} parts integrated · {step}."
    if point := snapshot.get("checkpoint"):
        line += f" Confirm to {point.reason} for {point.task}. Later steps may use model calls."
    if started != __version__:
        line += f" Started with Verrun {started}, continuing with {__version__}."
    return line
