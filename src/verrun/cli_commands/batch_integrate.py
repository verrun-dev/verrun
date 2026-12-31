"""Advance only the branch created for one feature. Record each transition before Git and after Git."""
from contextlib import contextmanager
import fcntl
import json
import os

from .. import commit, progress, together
from ..cli import cli
from ..core import Blocked, require, safe_path, write_json
from ..log_safety import read_regular
from . import batch_order as order


@contextmanager
def exclusive(local):
    fd = os.open(safe_path(local, "batch/lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Blocked("Another controller is integrating this feature") from exc
        yield


class Integration:
    def __init__(self, root, local, cfg, pin):
        self.root, self.local, self.cfg, self.pin = root, local, cfg, pin
        self.plan = order.load_order(root, local, pin)
        self.parts = self.plan["parts"]
        self.file = safe_path(local, "batch/progress.json")

    def inputs(self):
        return order.verify_inputs(self.root, self.local, self.cfg, self.plan, self.pin)

    def tip(self, part, base):
        return order.prove(self.root, self.local, self.cfg, part, base)

    def saved(self):
        try:
            state = json.loads(read_regular(self.file))
        except (ValueError, OSError, RecursionError) as exc:
            raise Blocked("Cannot read saved feature progress") from exc
        require(isinstance(state, dict) and set(state) == {"pin", "setup", "applied", "pending"},
                "Invalid feature progress")
        return state

    def inspect(self):
        head, stages = self.inputs()
        state = self.saved() if self.file.exists() else {
            "pin": self.pin, "setup": order.progress_setup(self.cfg, self.plan), "applied": [], "pending": None}
        require(state["pin"] == self.pin and order.matches_progress(self.cfg, self.plan, state["setup"]),
                "The saved feature run belongs to a different order or check setup")
        applied, pending = state["applied"], state["pending"]
        require(isinstance(applied, list) and len(applied) <= len(self.parts), "Invalid feature progress")
        base = self.plan["start"]
        for part, tip in zip(self.parts, applied):
            require(self.tip(part, base) == tip, "A prior delivery changed")
            base = tip
        if pending is not None:
            require(len(applied) < len(self.parts), "Unexpected pending commit")
            part = self.parts[len(applied)]
            require(pending == self.tip(part, base), "Pending delivery changed")
        require(head == base or (pending and head == pending), "Unexpected commit on the private branch")
        return state, base, stages

    def preview(self):
        state, base, stages = self.inspect()
        n = len(state["applied"])
        return {"branch": self.plan["branch"], "base": base, "applied": state["applied"],
                "pending": state["pending"], "remaining": [part["id"] for part in self.parts[n:]],
                "stages": stages, "acceptance": self.plan["acceptance"]}

    def advance(self, state, base, part):
        require(self.file.is_file() and self.inspect()[:2] == (state, base),
                "The feature or an earlier delivery changed during this task")
        tip = self.tip(part, base)
        head = order.checkout(self.root, self.plan)
        if state["pending"] is None:
            require(head == base, "The private branch moved during this task")
            state["pending"] = tip
            write_json(self.file, state)
        require(state["pending"] == tip and head in (base, tip), "Unexpected pending transition")
        require(self.saved() == state, "Saved progress changed before integration")
        if head == base:
            commit.git(self.root, "-c", "core.hooksPath=/dev/null", "merge", "--quiet", "--ff-only",
                       "--no-autostash", "--no-overwrite-ignore", tip, local_only=True)
        require(order.checkout(self.root, self.plan) == tip, "The private branch did not reach its expected commit")
        require(self.saved() == state, "Saved progress changed during integration")
        state["applied"].append(tip)
        state["pending"] = None
        write_json(self.file, state)
        progress.say(f"[VERRUN] {part['id']} · integrated {tip[:12]} on {self.plan['branch']}")
        return tip

    def run(self, dispatch):
        with exclusive(self.local):
            state, base, stages = self.inspect()
            if not self.file.exists():
                write_json(self.file, state)
            for part in self.parts[len(state["applied"]):]:
                if stages[part["id"]] != "COMPLETED":
                    require(order.checkout(self.root, self.plan) == base, "Unexpected private branch position")
                    result = dispatch(part)
                    if result:
                        return result
                base = self.advance(state, base, part)
                fresh, head, stages = self.inspect()
                require((fresh, head) == (state, base), "Feature progress changed after integration")
                if self.plan["version"] == 2:
                    from ..features.journal import checkpoint
                    checkpoint(self.root, state["applied"])
            if self.plan["version"] == 1:
                progress.say("All parts are on the private branch. The full build and owner check still need to run.")
                progress.say(f"  {cli()} check --integrated {self.pin}")
            return 0

    def check(self, cache, make_flow):
        """Only an explicit check runs the project and the owner's program outside batch isolation."""
        with exclusive(self.local):
            state, base, _ = self.inspect()
            require(len(state["applied"]) == len(self.parts), "The feature still has parts to integrate")
            keys = [part["id"] for part in self.parts]
            from ..verification.isolated_java import integration_cache
            managed = self.plan["version"] == 2
            with integration_cache(self.root, self.cfg["quality"], cache, managed=managed) as dependencies:
                result = together.run(self.root, self.cfg, self.local, dependencies, keys, self.plan["acceptance"],
                                      make_flow, managed=managed)
            require(self.inspect()[:2] == (state, base) and result["commit"] == base
                    and list(result["parts"].items()) == list(zip(keys, state["applied"]))
                    and not result["changed_since"], "The checked delivery differs from the integrated order")
            return result
