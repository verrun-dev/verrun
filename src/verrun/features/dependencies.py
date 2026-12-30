"""Derive the bookkeeping of ordered parts from the files they write.

    derive(parts, existing, *, appended=()) -> [Links, ...]

`parts` holds one (depends_on, files) for each part in build order: the earlier parts it names by number, from 1,
and every file it writes. `existing` holds the names of the files that are there now. Pure and deterministic:
standard library only, nothing from the engine, no command, model, file or Git call. What cannot be derived is
refused with ValueError. The message names positions and part IDs, never a file name: the names are untrusted.

A required source is proved at run time by all the files its part delivered, unchanged. A part that has lost
even one file to a later writer can therefore not be required any more. It is needed through those later
writers, and through the writers after them, until each required part is the last writer of all its files.
`appended` names files that later parts only add to, such as a changelog. A later writer of one replaces nothing,
but it is still a source of the next part that writes the file.

File names are compared as they are written. Shapes, paths, letter case and limits belong to feature_plan.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Links:
    id: str
    dependencies: list      # every part that comes first, in build order
    requires_source: list   # those of them whose delivered files must all be present, unchanged
    carries: list           # files of this part that exist already or that an earlier part writes


def derive(parts, existing, *, appended=()):
    result, last, written = [], {}, {}  # last: file -> its latest writer. written: part ID -> files it can lose
    for number, (depends_on, files) in enumerate(parts, 1):
        where, key = f"parts[{number - 1}]", f"F{number:03}"
        if not all(1 <= other < number for other in depends_on):
            raise ValueError(f"{where}.depends_on must name earlier parts by number, the first part is 1")
        taken = {last[path] for path in files if path in last}
        needs = _with_later_writers({f"F{other:03}" for other in depends_on} | taken, last, written)
        sources = [other for other in needs if _writers(other, last, written) <= {other}]
        for other in sorted(taken.difference(sources)):
            later = ", ".join(sorted(_writers(other, last, written) - {other}))
            raise ValueError(f"{where} writes a file last written by {other}, but {later} has replaced another file "
                             f"of {other} since. Join the parts that change files of {other}, or let separate parts "
                             "write those files from the start")
        result.append(Links(key, needs, sources, [path for path in files if path in existing or path in last]))
        written[key] = [path for path in files if path not in appended]
        last.update(dict.fromkeys(files, key))
    return result


def _writers(key, last, written):
    """The latest writers of the files a part wrote and can lose."""
    return {last[path] for path in written[key]}


def _with_later_writers(needs, last, written):
    found, waiting = set(), set(needs)
    while waiting:
        key = waiting.pop()
        found.add(key)
        waiting |= _writers(key, last, written) - found
    return sorted(found)
