"""Read-only checks before asking the owner to continue a private order."""
from copy import deepcopy

from .. import __version__
from ..cli import cli
from ..core import Blocked, State, require, safe_path
from ..workflow import Workflow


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
    return batch.preview()


def summary(snapshot, started):
    applied = len(snapshot["applied"])
    remaining = snapshot["remaining"]
    if snapshot["pending"]:
        step = f"recheck the pending commit for {remaining[0]}"
    elif remaining:
        step = f"continue with {remaining[0]}"
    else:
        step = "repeat the integrated checks"
    line = f"{applied} of {applied + len(remaining)} parts integrated · {step}."
    if started != __version__:
        line += f" Started with Verrun {started}, continuing with {__version__}."
    return line
