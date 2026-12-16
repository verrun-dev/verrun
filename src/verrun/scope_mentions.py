"""Files the refined specification names that are outside the approved scope.

No model call and no network: only the specification text and the file names already in the task's state are read.
The result is recomputed whenever it is shown, so no state or file format changes.
"""
from collections import Counter
import posixpath
import re

from .intake import HEADINGS

REPORTED = ("Scope", "Requirements", "Acceptance criteria")
assert set(REPORTED) <= set(HEADINGS)
LIMIT = 10  # paths named in one message; the rest are counted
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


def named_outside(spec, files, scope):
    """Workspace files named in the reported sections that are not in scope, in order of first mention.

    A token counts when it is the full path of a file, or a name with a dot that exactly one file has."""
    files = list(files)
    known = set(files)
    names = Counter(posixpath.basename(path) for path in files)
    owner = {posixpath.basename(path): path for path in files}
    inside = set(scope)
    found = {}
    for token in SPLIT.split(section_text(spec)):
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


def outside_scope(flow):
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
        return named_outside(spec, files, scope)
    except (OSError, KeyError, ValueError):
        return []


def shown(path):
    """A path made printable and shortened as existing messages do."""
    return "".join(c if c.isprintable() else "?" for c in path[:200])


def writable_answer(cfg, path):
    """Whether a task may change the file under [classification]."""
    rules = cfg["file_rules"]
    for label, allowed in (("test", rules.writable_test), ("production", rules.writable_production),
                           ("documentation", rules.writable_documentation)):
        if allowed(path):
            return f"a task may change it under [classification] as a {label} file"
    return "no task may change it under [classification]"


def listed(files):
    """The paths for one sentence: the first few, printable, and how many more."""
    names = [f"`{shown(path)}`" for path in files[:LIMIT]]
    return ", ".join(names) + (f" and {len(files) - LIMIT} more" if len(files) > LIMIT else "")
