"""Verify an explicit source prerequisite against the receiving task's actual baseline."""
from copy import deepcopy

from .core import Blocked, State, VerrunError, require, safe_path, sha
from .policy.candidate import deleted_files

UNRELEASED = "## Unreleased\n"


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
    files = expected_files(data)
    require(files, "No source changes")
    # archived_candidate checked this binding against the saved scope. Older approvals stay exact.
    scope = data["approvals"]["final"]["binding"]["scope"]
    shared = data["edits"].get("CHANGELOG.md") if scope.get("automatic_changelog") is True else None
    return files, shared


def expected_files(data):
    """One expectation per change for both the read-only preview and enforcement. None means absent."""
    from .commit import differing

    before, edits = data["baseline"]["manifest"], data["edits"]
    deleted = deleted_files(data)
    files = {}
    for path in differing(edits, before, deleted):
        if path in deleted:
            files[path] = None
        else:
            files[path] = {"kind": "X" if before.get(path, {}).get("kind") == "X" else "F",
                           "sha256": sha(edits[path].encode())}
    return files


def missing_files(root, expected, shared, manifest):
    """Absence from the manifest alone cannot prove deletion, e.g. a newly ignored file."""
    missing = []
    for name, entry in expected.items():
        current = manifest.get(name)
        if entry is None:
            if current is None or current.get("kind") == "M":
                try:
                    safe_path(root, name).lstat()
                except FileNotFoundError:
                    continue
                except (VerrunError, OSError):
                    pass
        elif current == entry or (name == "CHANGELOG.md" and new_notes(root, shared, entry, current)):
            continue
        missing.append(name)
    return missing


def new_notes(root, previous, expected, current):
    """Allow whole new notes: one block at EOF or immediately below Unreleased, or any number in the list there."""
    if not previous or not current or current.get("kind") != expected["kind"]:
        return False
    try:
        path = safe_path(root, "CHANGELOG.md")
        if not path.is_file() or path.is_symlink():
            return False
        content = path.read_bytes()
        if sha(content) != current["sha256"] or sha(previous.encode()) != expected["sha256"]:
            return False
        text = content.decode("utf-8")
    except (OSError, UnicodeError, VerrunError):
        return False
    extra = len(text) - len(previous)
    if extra <= 0:
        return False
    offsets = [len(previous)] if previous.endswith("\n") else []
    start = previous.find(UNRELEASED)
    if start >= 0 and (start == 0 or previous[start - 1] == "\n"):
        offsets.append(start + len(UNRELEASED))
    for index in offsets:
        block = text[index:index + extra]
        if not block.endswith("\n") or text[:index] + text[index + extra:] != previous:
            continue
        lines = [line for line in block.split("\n") if line]
        if lines and all(map(whole_note, lines)):
            return True
    return notes_in_list(previous, text)


def whole_note(line):
    return line.startswith("- ") and bool(line[2:].strip()) and line.isprintable()


def notes_in_list(approved, text):
    """Whether whole notes in the list under Unreleased are all that is new, as when parallel tasks are merged.

    Every approved line is there in its order. A new note stands before a note, a heading or the end, so it never
    takes over the rest of an approved note. A release, or any other text under the heading, ends the list.
    """
    left, lines = approved.splitlines(keepends=True), text.splitlines(keepends=True)
    start = next((i + 1 for i, line in enumerate(left) if line in (UNRELEASED, "## [Unreleased]\n")), 0)
    if not start or lines[:start] != left[:start]:
        return False
    # Both cursors only move forward, even for long histories and repeated blank lines.
    index = following = start
    in_list, added = True, False
    for line in lines[start:]:
        if index < len(left) and line == left[index]:
            index += 1
            group = line.startswith("###") and not any(map(str.isdigit, line))  # with a number it can be a release
            in_list = in_list and (group or line.startswith(("- ", " ", "\t", "\n")))
            continue
        following = max(index, following)
        while following < len(left) and not left[following].strip():
            following += 1
        after = left[following] if following < len(left) else "#"
        note = line.endswith("\n") and whole_note(line[:-1])
        if not (in_list and after.startswith(("- ", "#")) and (note or line == "\n")):
            return False
        added = added or note
    return added and index == len(left)


def check(flow, manifest):
    keys = flow.task.get("requires_source", [])
    require(isinstance(keys, list) and all(isinstance(k, str) for k in keys), "Invalid source requirements")
    for key in keys:
        try:
            expected, shared = required_files(flow, key)
        except (VerrunError, AttributeError, KeyError, TypeError, ValueError, OSError, IndexError) as error:
            raise EvidenceUnavailable(f"Required source from {key} cannot be verified. Check the completed task, "
                                      "its final approval, review, diff and GREEN evidence before retrying.") from error
        missing = missing_files(flow.root, expected, shared, manifest)
        if missing:
            raise SourceRequired(f"Required source from {key} is missing or differs: {', '.join(missing)}. "
                                 "Review and integrate its approved changes, including file modes, then retry.")
