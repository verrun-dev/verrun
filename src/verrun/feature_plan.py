"""A plan for a large new feature: an owner's proposal of parts, checked and put in order.

Pure and deterministic. Standard library only, nothing from the engine, no file, Git or model call.

    plan(document, existing) -> {"version": 1, "requirements": [...], "parts": [...]}

`document` is the owner's proposal. `existing` holds the repository-relative POSIX names of the files
that are there now. A proposal that breaks a rule is refused with ValueError. The message names a
position and a rule, never a value of the proposal: the proposal is untrusted text.

What a returned plan says, and nothing more:
- every requirement the owner listed belongs to at least one part that has a test file, and no part
  names a requirement the owner did not list
- every part writes at least one file, at most MAX_FILES in each list
- a file is written by one part, or by several that follow each other through requires_source
- a file that is there already is touched only by a part that says it carries it on
- only the last part in the returned order deletes files, and only implementation files it carries:
  a deletion is the last thing a plan does, so no part is built on a file that is gone
- the parts can be done in the order returned: every dependency comes before its dependant

It does not say that a part is the right size, that a test checks its requirement, or that the feature
works when the parts are done. The part IDs are provisional: nothing is registered here.
"""
import re

VERSION = 1
MAX_FILES = 16    # in each list of a part, as in the scope of a task
OWNER_FILES = 15  # a part with more files than this, both lists together, needs the owner: see owner_review
PART_KEYS = ("id", "title", "requirements", "dependencies", "requires_source", "implementation_files", "test_files")
OPTIONAL_KEYS = ("carries", "control", "contract", "description", "deletes", "kind")
PART_ID = re.compile(r"F[0-9]{3,6}")
REQUIREMENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
MAX_PARTS, MAX_REQUIREMENTS, MAX_PATH_BYTES, MAX_TITLE = 200, 500, 200, 200
CLOSED_ROOTS = (".git", ".verrun")


def _refuse(where, rule):
    raise ValueError(f"{where}: {rule}")


def _text(value, where, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        _refuse(where, "must be one line of printable text")
    return value


def _path(value, where):
    """A repository-relative POSIX file name: no root, no backslash, no empty, dot or closed segment."""
    if (not isinstance(value, str) or not value or not value.isprintable() or "\\" in value
            or len(value.encode("utf-8")) > MAX_PATH_BYTES):
        _refuse(where, "is not a repository-relative POSIX file name")
    segments = value.split("/")
    if (any(part in ("", ".", "..") or part != part.strip() for part in segments)
            or any(s.casefold() in CLOSED_ROOTS or s.casefold().startswith(".env") for s in segments)
            or segments[0].startswith("~") or ":" in segments[0]):
        _refuse(where, "is not a repository-relative POSIX file name")
    return value


def _strings(value, where, pattern, *, limit, empty=True):
    """A list of unique strings of one shape."""
    if not isinstance(value, list) or len(value) > limit or (not value and not empty):
        _refuse(where, "must be a list" + ("" if empty else " with at least one entry"))
    for index, item in enumerate(value):
        if not isinstance(item, str) or not pattern.fullmatch(item):
            _refuse(f"{where}[{index}]", "has an invalid ID")
    if len(set(value)) != len(value):
        _refuse(where, "names the same ID twice")
    return list(value)


def _paths(value, where, *, limit=MAX_FILES):
    if not isinstance(value, list):
        _refuse(where, "must be a list of file names")
    if len(value) > limit:
        _refuse(where, f"has more than {limit} files")
    return [_path(item, f"{where}[{index}]") for index, item in enumerate(value)]


def _same(name):
    """Two names that differ only in case are one file on a case-insensitive disk."""
    return name.casefold()


def _part(raw, index, requirements):
    where = f"parts[{index}]"
    if not isinstance(raw, dict):
        _refuse(where, "must be a table")
    if "kind" in raw:
        _refuse(f"{where}.kind", "only a separate first part can have kind scaffold")
    keys = set(raw)
    if not all(isinstance(key, str) for key in keys) or not set(PART_KEYS) <= keys <= set(PART_KEYS + OPTIONAL_KEYS):
        _refuse(where, "must have id, title, requirements, dependencies, requires_source, implementation_files "
                       "and test_files, and may have carries, control, contract, description and deletes")
    if not isinstance(raw["id"], str) or not PART_ID.fullmatch(raw["id"]):
        _refuse(f"{where}.id", "has an invalid ID")
    part = {
        "id": raw["id"],
        "title": _text(raw["title"], f"{where}.title", MAX_TITLE),
        "requirements": _strings(raw["requirements"], f"{where}.requirements", REQUIREMENT_ID,
                                 limit=MAX_REQUIREMENTS, empty=False),
        "dependencies": _strings(raw["dependencies"], f"{where}.dependencies", PART_ID, limit=MAX_PARTS),
        "requires_source": _strings(raw["requires_source"], f"{where}.requires_source", PART_ID, limit=MAX_PARTS),
        "implementation_files": _paths(raw["implementation_files"], f"{where}.implementation_files"),
        "test_files": _paths(raw["test_files"], f"{where}.test_files"),
    }
    if "description" in raw:
        body = raw["description"]
        if not isinstance(body, str) or not body.strip() or len(body) > 32768 or not all(
                c.isprintable() or c in "\n\t\u00a0\u202f" for c in body):
            _refuse(f"{where}.description", "must contain plain text or Markdown")
        part["description"] = body
    for position, name in enumerate(part["requirements"]):
        if name not in requirements:
            _refuse(f"{where}.requirements[{position}]", "is not among the requirements of the proposal")
    files = part["implementation_files"] + part["test_files"]
    if not files:
        _refuse(where, "writes no file")
    if len({_same(name) for name in files}) != len(files):
        _refuse(where, "names the same file twice")
    if part["id"] in part["dependencies"] or part["id"] in part["requires_source"]:
        _refuse(where, "depends on itself")
    if not set(part["requires_source"]) <= set(part["dependencies"]):
        _refuse(f"{where}.requires_source", "names a part that is not among the dependencies")
    carries = _paths(raw.get("carries", []), f"{where}.carries", limit=2 * MAX_FILES)
    if len(set(carries)) != len(carries) or not set(carries) <= set(files):
        _refuse(f"{where}.carries", "must name files of this part, each once")
    deletes = _paths(raw.get("deletes", []), f"{where}.deletes")
    if len(set(deletes)) != len(deletes) or not set(deletes) <= set(part["implementation_files"]) & set(carries):
        _refuse(f"{where}.deletes", "must name implementation files this part carries, each once")
    if deletes:
        part["deletes"] = deletes
    extra = {"carries": set(carries)}
    for key in ("control", "contract"):
        if key in raw:
            extra[key] = _path(raw[key], f"{where}.{key}")
    return part, extra


def _order(parts):
    """Dependencies first. Among the parts that are ready, the one the owner wrote first."""
    position = {part["id"]: index for index, part in enumerate(parts)}
    waiting = {part["id"]: set(part["dependencies"]) for part in parts}
    ordered = []
    while waiting:
        ready = [key for key, needs in waiting.items() if not needs]
        if not ready:
            stuck = ", ".join(str(position[key]) for key in sorted(waiting, key=position.get))
            _refuse("parts", f"the dependencies form a cycle among the parts at positions {stuck}")
        first = min(ready, key=position.get)
        ordered.append(parts[position[first]])
        del waiting[first]
        for needs in waiting.values():
            needs.discard(first)
    return ordered


def valid_scaffold(shell):
    return (isinstance(shell, dict) and set(shell) == {"system", "module"} and isinstance(shell["system"], str)
            and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", shell["system"]) is not None
            and isinstance(shell["module"], str) and len(shell["module"]) <= 64
            and re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", shell["module"]) is not None)


def normalized(document):
    """A scaffold is a separate base commit before the first task. No writer scope may hide inside it."""
    if not isinstance(document, dict):
        _refuse("document", "must have exactly version, requirements and parts")
    parts = document.get("parts")
    first = parts[0] if isinstance(parts, list) and parts else None
    if isinstance(first, dict) and first.get("kind") == "scaffold":
        if "scaffold" in document or first.get("id", "F000") != "F000":
            _refuse("parts[0]", "use exactly one scaffold, optionally named F000")
        shell = {k: v for k, v in first.items() if k not in {"kind", "id"}}
        if set(shell) == {"scaffold"}:
            shell = shell["scaffold"]
        document = {**document, "scaffold": shell, "parts": parts[1:]}
    if "scaffold" in document and not valid_scaffold(document["scaffold"]):
        _refuse("scaffold", "name the build system and one simple lowercase module name")
    return document


def plan(document, existing):
    """Check an owner's proposal against the files that exist and return its parts in a workable order."""
    document = normalized(document)
    if set(document) - {"scaffold"} != {"version", "requirements", "parts"}:
        _refuse("document", "must have exactly version, requirements and parts")
    if type(document["version"]) is not int or document["version"] != VERSION:
        _refuse("version", f"must be {VERSION}")
    if not isinstance(existing, (set, frozenset)) or not all(isinstance(name, str) for name in existing):
        _refuse("existing", "must be a set of file names")
    requirements = _strings(document["requirements"], "requirements", REQUIREMENT_ID,
                            limit=MAX_REQUIREMENTS, empty=False)
    raw_parts = document["parts"]
    if not isinstance(raw_parts, list) or not raw_parts or len(raw_parts) > MAX_PARTS:
        _refuse("parts", "must be a list with at least one part")
    known = set(requirements)
    checked = [_part(raw, index, known) for index, raw in enumerate(raw_parts)]
    parts = [part for part, _ in checked]
    if "scaffold" in document and any(part["id"] == "F000" for part in parts):
        _refuse("parts", "F000 is reserved for the scaffold")
    extras = {part["id"]: extra for part, extra in checked}
    position = {}
    for index, part in enumerate(parts):
        if part["id"] in position:
            _refuse(f"parts[{index}].id", "is the ID of an earlier part")
        position[part["id"]] = index
    for index, part in enumerate(parts):
        for key in ("dependencies", "requires_source"):
            for place, name in enumerate(part[key]):
                if name not in position:
                    _refuse(f"parts[{index}].{key}[{place}]", "names a part that is not in the proposal")
    ordered = _order(parts)

    there = {_same(name) for name in existing}
    writers = {}  # file -> the IDs of the parts that write it, in the order of the plan
    for part in ordered[:-1]:
        if "deletes" in part:
            _refuse(f"parts[{position[part['id']]}].deletes", "only the last part of a plan deletes files")
    for part in ordered:
        index, carried = position[part["id"]], {_same(name) for name in extras[part["id"]]["carries"]}
        for name in part["implementation_files"] + part["test_files"]:
            file, before = _same(name), writers.setdefault(_same(name), [])
            if not before and file not in there:
                if file in carried:
                    _refuse(f"parts[{index}].carries",
                            "names a file that no earlier part writes and that does not exist")
            elif file not in carried:
                _refuse(f"parts[{index}]", "writes a file that exists already" if not before else
                        "writes a file of another part without carrying it on")
            elif before and before[-1] not in part["requires_source"]:
                _refuse(f"parts[{index}].requires_source", "must name the part that wrote a carried file last")
            before.append(part["id"])
    for part in ordered:
        index, extra = position[part["id"]], extras[part["id"]]
        if "control" in extra and _same(extra["control"]) in writers:
            _refuse(f"parts[{index}].control", "names a file that a part writes: a control is not written by the plan")
        if "contract" in extra:
            contract = _same(extra["contract"])
            if contract in {_same(name) for name in part.get("deletes", ())}:
                _refuse(f"parts[{index}].contract", "names a file that this part deletes")
            allowed = set(part["dependencies"]) | {part["id"]}
            if contract not in there and not allowed & set(writers.get(contract, ())):
                _refuse(f"parts[{index}].contract", "names a file that neither exists nor is written by this part "
                                                    "or one of its dependencies")
    tested = {name for part in ordered if part["test_files"] for name in part["requirements"]}
    for index, name in enumerate(requirements):
        if name not in tested:
            _refuse(f"requirements[{index}]", "belongs to no part that has a test file")
    result = {"version": VERSION, "requirements": requirements, "parts": ordered}
    if "scaffold" in document:
        result["scaffold"] = dict(document["scaffold"])
    return result


def owner_review(planned, limit=OWNER_FILES):
    """The IDs of the parts of a returned plan with more than the configured number of files: those need the owner."""
    return [part["id"] for part in planned["parts"]
            if len(part["implementation_files"]) + len(part["test_files"]) > limit]


def differences(answers, observed):
    """Where observed numbers differ from an owner's answers, as "case.field" in sorted order.

    Both are {case: {field: whole number}}. Every number is compared by itself, so a total that happens to
    be right does not hide a count or a discount that is wrong. A field that is missing in the observed
    numbers differs. Nothing is evaluated: the values are compared as the integers they are.
    """
    for name, value in (("answers", answers), ("observed", observed)):
        if not isinstance(value, dict) or not all(
                isinstance(case, str) and REQUIREMENT_ID.fullmatch(case) and isinstance(fields, dict) and all(
                    isinstance(field, str) and REQUIREMENT_ID.fullmatch(field) and type(number) is int
                    for field, number in fields.items()) for case, fields in value.items()):
            _refuse(name, "must be cases of named whole numbers")
    if not answers or not all(answers.values()):
        _refuse("answers", "must have at least one case, and a number in every case")
    return sorted(f"{case}.{field}" for case, fields in answers.items() for field, number in fields.items()
                  if observed.get(case, {}).get(field) != number)


def pinned_preserve(part):
    """A fallback refinement must keep the proof promised in a pinned refactoring."""
    spec = part.get("specification")
    detail = spec.get("refinement") if isinstance(spec, dict) else None
    return isinstance(detail, dict) and detail.get("verification") == "preserve"


def scope_matches(part, detail):
    """Whether a refined scope is the pinned one: the same files to write, and the same files to delete.

    `part` is a part of a plan ("deletes") or of a registered order ("delete_files").
    """
    pinned = part.get("delete_files", part.get("deletes", []))
    return ((not pinned_preserve(part) or detail.get("verification") == "preserve")
            and sorted(detail.get("delete_files") or []) == sorted(pinned)
            and all(sorted(detail.get(k, [])) == sorted(part[k]) for k in ("test_files", "implementation_files")))
