"""Bounded test-writer hints from the approved scope and technology configuration."""
import json
from pathlib import PurePosixPath

from .core import Blocked, relative_path
from .quality import red_file
from .test_selectors import valid_selector


LIMIT = 1024


def selection(rule, suite, files):
    """Use the controller's selector rules. Never include command arguments or infer a package."""
    kind = rule.get("selector_kind", "legacy")
    if not valid_selector(suite, files, kind):
        return None
    try:
        path = red_file(files, suite, kind)
    except Blocked:
        return None
    return {"file": path, "suite": suite, "kind": kind,
            **{key: rule[key] for key in ("java", "uses") if key in rule}}


def locations(cfg, task, detail, allowed, manifest):
    """Look up paths in the approved manifest, independently of the size of the rest of the tree."""
    files = task.get("test_files")
    if not files or manifest is None or list(allowed) != files or detail.get("test_files") != files:
        return None
    if task.get("verification") != detail.get("verification"):
        return None
    quality, rules = cfg["quality"], cfg["file_rules"]
    modules = quality.get("modules", ())
    selected = None
    if task.get("verification") == "red" or (task.get("verification") == "preserve" and task.get("red_suite")):
        selected = selection(quality["red"], task.get("red_suite"), files)
        if not selected or selected["suite"] != detail.get("red_suite"):
            return None

    def valid(path):
        try:
            relative_path(path)
        except Blocked:
            return False
        return path.isprintable() and rules.writable_test(path)

    # Examples have already been named as read context. Never search for additional files.
    examples = {}
    for path in sorted(detail.get("paths", ())):
        if path not in files and (manifest.get(path) or {}).get("kind") in ("F", "X") and valid(path):
            examples.setdefault(PurePosixPath(path).parent, path)
    result = {"targets": []}
    if selected:
        result["selection"] = selected
    for path in files:
        module = path.partition("/")[0]
        kind = (manifest.get(path) or {}).get("kind") if path in manifest else "M"
        if not valid(path) or kind not in ("F", "X", "M") or (modules and module not in modules):
            return None
        target = {"file": path, "baseline": "new" if kind == "M" else "existing"}
        if modules:
            target["module"] = module
        if example := examples.get(PurePosixPath(path).parent):
            target["example"] = example
        result["targets"].append(target)

    # Drop whole rows, keeping the selected test first. Never truncate a path or JSON.
    if selected:
        result["targets"].sort(key=lambda target: target["file"] != selected["file"])
    while result["targets"]:
        text = json.dumps(result, separators=(",", ":"))
        if len(text) <= LIMIT:  # ASCII JSON
            return text
        result["targets"].pop()
        result["omitted"] = len(files) - len(result["targets"])
    return None
