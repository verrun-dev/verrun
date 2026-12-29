"""Where a batch stops, which work does not wait for it, and one next step, in plain words.

A pure decision over facts that others have read. It never looks at a checkout, changes the order of the queue or
gives an approval. Which task comes first, and why others wait, is decided in batch_decisions.

A command it names only reads, except the merge of a branch that is known to hold what is missing. It never asks for
less than a task requires.
"""
from dataclasses import dataclass
import shlex

from ..cli import cli
from ..kernel import INTERRUPTED

# Dependencies that never finish by themselves: the word after the ID in a list, and the end of a sentence.
STUCK = {
    "cycle": ("cycle", " in a dependency cycle"),
    "missing": ("not registered", ", which is not registered"),
    "cancelled": ("closed", ", which is closed without a verified result"),
    "filtered_out": ("other priority", ", which the priority filter leaves out"),
}


@dataclass(frozen=True)
class Source:
    """What this checkout holds of one finished part. With a reason, nothing more is known about it."""
    id: str
    reason: str | None = None  # source_unknown or evidence_unavailable
    missing: tuple = ()        # its files that are not as approved here
    changed: tuple = ()        # those of the missing that are not as before the part either
    uncommitted: tuple = ()    # those of the missing that the last commit does not hold as they are
    branch: str = "unknown"    # merged, unmerged, gone, or other when it does not hold what was approved

    @property
    def here(self):
        return not (self.reason or self.missing)

    @property
    def mergeable(self):
        """Whether a merge brings in what is missing, and meets no uncommitted work in those files. Only a file that is
        still as before the part proves that it is not here: a squash merge leaves its branch unmerged."""
        return self.branch == "unmerged" and not self.uncommitted and len(self.changed) < len(self.missing)


def unmet(dependency):
    """One unmet dependency in a list, with a word when waiting is not enough."""
    word = STUCK.get(dependency["reason"])
    return f"{dependency['id']} ({word[0]})" if word else dependency["id"]


def note(first, pending, stages, waits, sources, started=()):
    """Where this queue stops and one valid step, or None when there is nothing to add.

    waits: the unmet dependencies of each open task, with their reasons. sources: what the checkout holds of each
    finished part, or None when the view has not read it. started: open tasks approved on exactly this source.
    """
    if first is None:
        return _nothing_starts(pending, waits) if pending else None

    def lacks(item):
        """What a task requires and this view has not found here. The engine takes no source from outside the
        dependencies."""
        linked = item.get("dependencies") or ()
        return [req for req in item.get("requires_source") or ()
                if sources is None or req not in linked or not sources[req].here]

    key, task = first
    lacking = lacks(task)
    unlinked = [req for req in lacking if req not in (task.get("dependencies") or ())]
    goes_on = [other for other, item in pending if other != key and not waits[other]
               and stages[other] not in INTERRUPTED and not lacks(item)]
    merges = False
    if stages[key] in INTERRUPTED:  # run-all stops here before it looks at the source
        text, step = f"Batch stops at {key}, which is {stages[key]}.", f"{cli()} status {key}"
        if lacking and sources is not None:
            text += f" It also lacks verified source from {_names(lacking)}."
    elif unlinked:
        why = "not among its dependencies" if unlinked[0] in stages else "not registered"
        text = f"Batch stops at {key}: it requires source from {unlinked[0]}, which is {why}."
        step = f"correct .verrun/local/tasks/{key}/intake.json"
    elif lacking and sources is None:
        text = f"Batch starts with {key}, which needs the approved source of {_names(lacking)} in this checkout."
        step = "add --json to this command to check it"
    elif lacking:
        cause, step, merges = _source_step(key, [sources[req] for req in lacking])
        text = f"Batch stops at {key}: {cause}"
    else:
        absent = [part for part in (sources[dep] for dep in task.get("dependencies") or () if sources is not None)
                  if part.mergeable]
        if not absent or key in started:
            return None
        text, goes_on = f"{key} is next, but {_unmerged(absent)}, and --depends-on only sets the order.", []
        step, merges = f"if {key} needs the changes, {_merge(absent[0])}", True
    started = [other for other in started if merges and other != key]
    if started:
        step = (f"finish {_names(started)} first, because a new commit clears {_fit(started, 'its', 'their')} "
                f"approvals. Then {step}")
    goes_on = [other for other in goes_on if other not in started]
    if goes_on:
        text += f" {_names(goes_on)} {_fit(goes_on, 'does', 'do')} not wait for this."
    return f"{text} Next: {step}"


def _source_step(key, lacking):
    """The cause, the step, and whether it is a merge, for the first part that a task lacks source from."""
    part, branch = lacking[0], f"verrun/{lacking[0].id}"
    if part.reason == "source_unknown":
        return (f"this checkout cannot be read, so the source of {part.id} is not checked.",
                f"see why with {cli()} check", False)
    if part.reason:
        return (f"the saved evidence of {part.id} cannot be verified. This does not show that its source is missing.",
                f"check the final approval, review, diff and GREEN evidence in .verrun/local/{part.id}", False)
    files = part.uncommitted or part.missing
    cause = f"{_names(files)} {_fit(files, 'is', 'are')} not as approved in {part.id}"
    has = _fit(files, "has", "have")
    if part.uncommitted:
        return (f"{cause}, and {has} uncommitted changes.",
                f"look at them with git status --ignored -- {_paths(files)}", False)
    if part.branch == "unknown":
        return f"{cause}, and Git cannot tell whether {branch} is merged.", "see why with git fsck", False
    if part.mergeable:
        parts = [part for part in lacking if part.mergeable]
        return (f"{_unmerged(parts)}, and {key} requires {_fit(parts, 'its', 'their')} approved source.",
                _merge(part), True)
    if part.branch == "merged" or len(part.changed) == len(part.missing):
        why = f"although {branch} is merged" if part.branch == "merged" else f"and {has} other changes"
        # Only a branch that holds what was approved has anything to compare with.
        step = (f"see what differs with git diff {branch} -- {_paths(files)}" if part.branch in ("merged", "unmerged")
                else f"compare with the approved change in {cli()} diff {part.id}")
        return f"{cause}, {why}.", step, False
    lost = f"there is no branch {branch}" if part.branch == "gone" else f"neither is the branch {branch}"
    return f"{cause}, and {lost}.", f"see how to bring it in with {cli()} status {part.id}", False


def _nothing_starts(pending, waits):
    """No open task has all its dependencies. Name one that waiting does not solve, and where to look."""
    key, other, reason = next((key, found["id"], found["reason"]) for key, _ in pending for found in waits[key]
                              if found["reason"] in STUCK)
    if reason == "cycle":
        key, other = _on_the_cycle(key, waits)
    text = f"Nothing can start: {key} waits for {other}{STUCK[reason][1]}."
    if reason == "cancelled":
        return f"{text} Next: see why with {cli()} status {other}"
    if reason == "filtered_out":
        return f"{text} Next: run the batch without --priority"
    return f"{text} Next: correct the dependencies in .verrun/local/tasks/{key}/intake.json"


def _on_the_cycle(key, waits):
    """A task can wait for a cycle without being on it. Follow the wait until a task comes back: that one is."""
    def onward(key):
        return next(found["id"] for found in waits[key] if found["reason"] == "cycle")
    seen = set()
    while key not in seen and onward(key) in waits:  # the priority filter can leave out the rest of the cycle
        seen.add(key)
        key = onward(key)
    return key, onward(key)


def _unmerged(parts):
    return f"{_names([f'verrun/{part.id}' for part in parts])} {_fit(parts, 'is', 'are')} not merged into this checkout"


def _merge(part):
    return f"review the branch and run git merge verrun/{part.id}"


def _paths(files):
    """The files that _names shows, for a command that only reads."""
    return shlex.join(files[:3])


def _names(items):
    """A, B and C. Beyond three the rest are counted."""
    shown = list(items)
    if len(shown) > 3:
        shown = [*shown[:3], f"{len(shown) - 3} more"]
    return " and ".join(part for part in (", ".join(shown[:-1]), shown[-1]) if part)


def _fit(items, one, many):
    return one if len(items) == 1 else many
