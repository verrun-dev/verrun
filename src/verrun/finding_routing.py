"""Route review findings to writers using the approved scope."""
from pathlib import Path
import re


def scope_of(task):
    """The files the writers can edit: the approved test files and implementation files."""
    return {*(task.get("test_files") or []), *(task.get("implementation_files") or [])}


def routed_edits(task, item, updated=frozenset()):
    """The files a finding names in its edits that a writer may change: in scope, and not a file whose existing
    test lines only the engine changes (an approved test update)."""
    scope = scope_of(task)
    return [path for path in item.get("edits") or [] if path in scope and path not in updated]


def outside_scope(task, found):
    """The blocking findings whose edits name files and none of them is in scope: no writer can resolve them."""
    scope = scope_of(task)
    return [item for item in found if item.get("severity") == "blocking" and item.get("edits")
            and not any(path in scope for path in item["edits"])]


def edits_route(task, item, updated=frozenset()):
    """None when the edits of a finding leave no file for a writer, else the writer: implementation when any file
    is an implementation file (also one that is a test file too), otherwise tests. A test file among the edits of an
    implementation finding also sends the test writer first (see edits_test_writer)."""
    paths = routed_edits(task, item, updated)
    if not paths:
        return None
    production = set(task.get("implementation_files") or [])
    return "implementation" if any(path in production for path in paths) else "tests"


def edits_test_writer(task, item, updated=frozenset()):
    """Whether the edits of a finding name an approved test file for the test writer. A file listed as both a test
    file and an implementation file is not one: it keeps the implementation route."""
    production = set(task.get("implementation_files") or [])
    return any(path not in production for path in routed_edits(task, item, updated))


def test_writer_first(task, found, flagged, updated=frozenset()):
    """Whether the test writer corrects first: a finding's edits name a test file (also next to an implementation
    file: both writers then correct it), or the reviewer flagged test changes and a finding has no edits to decide
    it (or there is no finding to decide)."""
    if any(edits_test_writer(task, item, updated) for item in found):
        return True
    routes = [edits_route(task, item, updated) for item in found]
    return bool(flagged and (not found or None in routes))


def implementation_findings(task, found, guess=True, updated=frozenset()):
    """The blocking findings that are not about tests alone, for the implementation writer; nothing is dropped.

    A finding whose edits name approved files goes by them: to the implementation writer unless every such file is a
    test file. For the others the text decides when guess is true; with guess false they all go to the implementation
    writer. The rest of this describes that guess.

    A finding is about tests alone when its text names an approved test file and no approved implementation file.
    A file is named by its path, by its file name or by the end of its path from a folder on, with or without a
    line number. Another path that only holds the file name is another file: T.kt is not named by T.kt/README.md
    or by other/T.kt. A finding that names no file, or a file name shared by a test file and a production file,
    goes to the implementation writer."""
    tests = list(task.get("test_files") or [])
    production = list(task.get("implementation_files") or [])

    def names(text, files):
        for name in files:
            # The whole path as it is written, folders included, so that it can be held against the approved one.
            written = rf"(?<![\w./-])((?:[\w.-]+/)*{re.escape(Path(name).name)})(?::\d+)?(?![\w/-])(?!\.\w)"
            for found in re.finditer(written, text):
                path = found.group(1).removeprefix("./")
                if path == name or name.endswith("/" + path):
                    return True
        return False

    def guessed(item):
        return not (names(item["text"], tests) and not names(item["text"], production))

    kept = []
    for item in found:
        route = edits_route(task, item, updated)
        if route == "implementation" or (route is None and (not guess or guessed(item))):
            kept.append(item)
    return kept


def findings_summary(found, step):
    """One line that counts the findings of a review and says what happens to them."""
    blocking = sum(1 for item in found if item["severity"] == "blocking")
    notes = len(found) - blocking
    counted = f"{blocking} blocking finding{'s' * (blocking != 1)}"
    if notes:
        counted += f", {notes} note{'s' * (notes != 1)}"
    return f"[VERRUN] {counted} · {step}"
