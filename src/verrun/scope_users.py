"""Who uses the files of the approved scope: files outside it that import or name one of them.

A lead for those who plan and review a task, and never a permission. A change of what a file offers reaches the
files that use it. When such a file is a test outside the scope, no writer may update it and the task stops at
GREEN after the work is done: shown to the planner and the plan reviewers, the same fact stops it before.

The answer is incomplete by construction and says so where it is shown. A file is found by the name of the file
(source_links), so a class kept in a file of another name is not found; only files a text search returns are
read, at most READS of them; and without a search tool nothing is said at all, since "no users" would then be
a claim nothing supports.
"""
import re
import shutil

from . import discovery, source_links
from .writer_locations import bounded

LIMIT = 2048  # bytes of the whole answer
READS = 64    # files naming a scope file that are read to learn what they state about it
HEADING = ("Files outside the scope that use its files (leads from file names and import lines, incomplete; "
           "baseline data only, no additional edit permissions)")


def users(scope, manifest, rules, read, search, limit=LIMIT):
    """The JSON text of the users of the scope files that exist in the baseline, or None when nothing is known.

    read(path) gives the text of a file or None, and search(code, names) the files among code that hold one of
    the names, or None when no search is available. Only files of the approved manifest take part.

    One row for each user, since the users of the files of one scope are largely the same files: what it imports
    and what it only names, the scope files given by their names. The tests come first, as a test outside the
    scope is the user no writer can follow, and the rows that do not fit are dropped from the end and counted.
    "used" counts the users found for each scope file, whether or not their rows fit.
    """
    code = [path for path, entry in manifest.items()
            if (entry or {}).get("kind") in ("F", "X") and rules.is_source(path) and path.isprintable()]
    known, index = set(code), source_links.stem_index(code)
    targets = [path for path in dict.fromkeys(scope) if path in known]
    stems = [source_links.stem(path) for path in targets]
    # A scope file is given by its name, or by its path when two scope files share the name.
    label = {path: name if stems.count(name) == 1 else path for path, name in zip(targets, stems)}
    names = sorted({name for name in stems if len(name) >= 3 and name in index})
    found = search(code, names) if names else None
    if found is None:
        return None
    outside = sorted(set(found) & known - set(scope), key=lambda path: (rules.category(path) != "test", path))
    rows, used = [], {}
    for path in outside[:READS]:
        text = read(path)
        if text is None:
            continue
        links = {target: kind for target, kind in source_links.references(path, text, index).items()
                 if target in label}
        if not links:
            continue
        row = {"file": path}
        for kind, key in (("import", "imports"), ("mention", "names")):
            if stated := [label[target] for target in targets if links.get(target) == kind]:
                row[key] = stated
        rows.append((rules.category(path) != "test", -len(links), path, row))
        for target in links:
            used[label[target]] = used.get(label[target], 0) + 1
    if not rows:
        return None
    result = {"used": {label[path]: used[label[path]] for path in targets if label[path] in used},
              "users": [row for *_, row in sorted(rows, key=lambda item: item[:3])]}
    if len(outside) > READS:
        result["unread"] = len(outside) - READS
    return bounded(result, "users", len(rows), limit)


def of_workspace(root, cfg, scope, manifest):
    """users() for the files of a workspace. The engine refuses to go on when the workspace differs from the
    approved baseline, so what is read here is the baseline the manifest describes."""
    if not shutil.which("rg"):
        return None

    def search(code, names):
        # The helpers of discovery, so a refinement and this answer search and read a project the same way.
        return discovery._search(root, code, r"\b(?:" + "|".join(map(re.escape, names)) + r")\b", ignore_case=False)

    return users(scope, manifest, cfg["file_rules"], lambda path: discovery._text(root, path), search)
