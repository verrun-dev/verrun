"""Verify an explicit source prerequisite against the receiving task's actual baseline."""
from copy import deepcopy

from .core import Blocked, State, VerrunError, require, safe_path, sha


class SourceRequired(Blocked):
    """A missing prerequisite is retryable without freezing an incomplete first baseline."""


class EvidenceUnavailable(SourceRequired):
    """An unreadable archive alone is not proof of drift in the receiving task."""


def required_files(flow, key):
    from . import commit, delivery  # commit imports Rules

    # A prior task is read as one saved snapshot. Never acquire a second task lock or run its workflow.
    task = deepcopy(flow.cfg["tasks"][key])
    require(task["id"] == key and key != flow.task["id"] and key in flow.task["dependencies"],
            "Invalid source dependency")
    local = safe_path(flow.root, flow.cfg["verrun"]["local_directory"])
    state = State(safe_path(local, key), task)
    data = state.data
    require(data["stage"] == "COMPLETED", "Task is not complete")
    prior = type(flow)(flow.root, flow.cfg, task, state, None, None)
    candidate = delivery.archived_candidate(prior)
    require(candidate and commit.candidate_evidence(data, candidate)["tests"] > 0,
            "Missing approved candidate or passing tests")
    base = data["baseline"]
    before = base["manifest"]
    require(commit.fingerprint(before) == base["fingerprint"], "Invalid archived manifest")
    paths = commit.differing(data["edits"], before)
    require(paths, "No source changes")
    return {path: {"kind": "X" if before.get(path, {}).get("kind") == "X" else "F",
                   "sha256": sha(data["edits"][path].encode())} for path in paths}


def check(flow, manifest):
    keys = flow.task.get("requires_source", [])
    require(isinstance(keys, list) and all(isinstance(k, str) for k in keys), "Invalid source requirements")
    for key in keys:
        try:
            expected = required_files(flow, key)
        except (VerrunError, AttributeError, KeyError, TypeError, ValueError, OSError, IndexError) as error:
            raise EvidenceUnavailable(f"Required source from {key} cannot be verified. Check the completed task, "
                                      "its final approval, review, diff and GREEN evidence before retrying.") from error
        missing = [name for name, entry in expected.items() if manifest.get(name) != entry]
        if missing:
            raise SourceRequired(f"Required source from {key} is missing or differs: {', '.join(missing)}. "
                                 "Review and integrate its approved changes, including file modes, then retry.")
