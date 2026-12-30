"""Files the refined specification names that are outside the approved scope.

No model call and no network: only the specification text and the file names already in the task's state are read.
The result is recomputed whenever it is shown, so no state or file format changes.
"""
from collections import Counter
import posixpath
import re

from .intake import HEADINGS
from .policy.write_access import implementation_kind, test_candidate

REPORTED = ("Scope", "Requirements", "Acceptance criteria")
assert set(REPORTED) <= set(HEADINGS)
LIMIT = 10  # paths named in one message; the rest are counted
KEPT = re.compile(r"\b(not|no|never|unchanged|untouched|without)\b|n't\b", re.IGNORECASE)
ASKED = re.compile(r"\b(add|append|chang|creat|delet|edit|extend|insert|modif|put|remov|renam|replac|rewrit|set|updat|writ)",
                   re.IGNORECASE)
SPLIT = re.compile(r"[\s`'\"()\[\]{}<>,;:*|]+")


def heading_name(line):
    """The section a '## ' line starts, as intake.validate_refinement reads it: a trailing (note) is dropped."""
    return re.sub(r"\s+\([^()]+\)$", "", line[3:].strip()).casefold()


def section_text(spec):
    """The text of the reported sections only. A section runs from its heading to the next '## ' heading."""
    wanted = {name.casefold() for name in REPORTED}
    kept, inside = [], False
    for line in spec.splitlines():
        if line.startswith("## "):
            inside = heading_name(line) in wanted
        elif inside:
            kept.append(line)
    return "\n".join(kept)


def named_outside(spec, files, scope, *, changed=False):
    """Workspace files named in the reported sections that are not in scope, in order of first mention.

    A token counts when it is the full path of a file, or a name with a dot that exactly one file has.
    With changed, only a sentence that asks for a change counts: not one that reads the file, and not one that says
    what is not done, such as "make no change to pom.xml"."""
    files = list(files)
    known = set(files)
    names = Counter(posixpath.basename(path) for path in files)
    owner = {posixpath.basename(path): path for path in files}
    inside = set(scope)
    found = {}
    text = section_text(spec)
    if changed:
        text = "\n".join(part for part in re.split(r"(?<=[.;])\s+|\n", text) if ASKED.search(part) and not KEPT.search(part))
    for token in SPLIT.split(text):
        token = token[2:] if token.startswith("./") else token
        token = token.rstrip(".")
        if token in known and ("/" in token or "." in token):
            path = token
        elif token and "/" not in token and "." in token and names.get(token) == 1:
            path = owner[token]
        else:
            continue
        if path not in inside:
            found[path] = True
    return list(found)


def outside_scope(flow, *, changed=False):
    """The files the specification of this task names outside its approved scope.

    The approved scope is read from flow.data['refinement'], the source of the scope approval binding. The
    workspace files are the source manifest of the baseline; a missing tracked file (kind M) is not a file."""
    try:
        detail = flow.data.get("refinement")
        baseline = flow.data.get("baseline")
        if not detail or not baseline:
            return []
        files = [path for path, entry in baseline["manifest"].items() if entry.get("kind") != "M"]
        scope = [*detail["test_files"], *detail["implementation_files"]]
        spec = flow.spec_path.read_text(encoding="utf-8")
        return named_outside(spec, files, scope, changed=changed)
    except (OSError, KeyError, ValueError):
        return []


def contradictions(flow):
    """The named files that make the task impossible as it stands: the specification asks for a change of a file that
    is outside the scope and that no task may change. These stop an automatic run. Every other file outside the scope
    is only shown at the scope approval: a specification often names files to say that they stay as they are."""
    return [path for path in outside_scope(flow, changed=True) if not writable_as(flow.cfg, path)]


def shown(path):
    """A path made printable and shortened as existing messages do."""
    return "".join(c if c.isprintable() else "?" for c in path[:200])


def writable_as(cfg, path):
    """The kind of file a task may change it as under [classification], or None."""
    return "test" if test_candidate(cfg, path) else implementation_kind(cfg, path)


def writable_answer(cfg, path):
    """Whether a task may change the file under [classification]."""
    label = writable_as(cfg, path)
    if label in {"contract", "build"}:
        return f"a task may propose it as an existing {label} file for owner approval"
    return (f"a task may change it under [classification] as a {label} file" if label
            else "no task may change it under [classification]")


def listed(files):
    """The paths for one sentence: the first few, printable, and how many more."""
    names = [f"`{shown(path)}`" for path in files[:LIMIT]]
    return ", ".join(names) + (f" and {len(files) - LIMIT} more" if len(files) > LIMIT else "")
