"""Bounded writer hints from the approved scope, the baseline manifest and the technology configuration."""
import json
from pathlib import PurePosixPath

from .core import Blocked, relative_path
from .kernel.config_primitives import module_for
from .quality import red_file
from .test_selectors import valid_selector


LIMIT = 1024
# A task refined by an engine that stores PromptContext's marker gets every row of a scope of the size the
# refiner may name: 16 files with an example each were measured at 2 994 bytes for ordinary Kotlin paths.
FULL_LIMIT = 4096
IMPLEMENTATION_LIMIT = 2048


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


def bounded(result, key, total, limit):
    """The JSON text with whole rows dropped from the end until it fits. Never truncate a path or JSON."""
    while result[key]:
        text = json.dumps(result, separators=(",", ":"))
        if len(text) <= limit:  # ASCII JSON
            return text
        result[key].pop()
        result["omitted"] = total - len(result[key])
    return None


def implementation(cfg, task, allowed, manifest, limit=IMPLEMENTATION_LIMIT):
    """Which of the files this writer may change exist in the baseline, and what kind each is.

    The edit contract treats a new file and an existing one differently, and the writer otherwise has to open
    every path to learn which is which. Lookups in the approved manifest only: nothing is searched or read.
    """
    files = task.get("implementation_files")
    if not files or manifest is None or not allowed or any(path not in files for path in allowed):
        return None
    quality, rules = cfg["quality"], cfg["file_rules"]
    modules = quality.get("modules", ())
    result = {"files": []}
    for path in allowed:
        try:
            relative_path(path)
        except Blocked:
            return None
        kind = (manifest.get(path) or {}).get("kind") if path in manifest else "M"
        category = rules.category(path)
        if not path.isprintable() or kind not in ("F", "X", "M") or category == "test":
            return None
        row = {"file": path, "baseline": "new" if kind == "M" else "existing", "kind": category}
        if modules and (module := module_for(quality, path)):
            row["module"] = module
        result["files"].append(row)
    return bounded(result, "files", len(allowed), limit)


def locations(cfg, task, detail, allowed, manifest, limit=LIMIT):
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
        module = module_for(quality, path) if modules else ""
        kind = (manifest.get(path) or {}).get("kind") if path in manifest else "M"
        if not valid(path) or kind not in ("F", "X", "M") or (modules and not module):
            return None
        target = {"file": path, "baseline": "new" if kind == "M" else "existing"}
        if modules:
            target["module"] = module
        if example := examples.get(PurePosixPath(path).parent):
            target["example"] = example
        result["targets"].append(target)

    # Drop whole rows, keeping the selected test first.
    if selected:
        result["targets"].sort(key=lambda target: target["file"] != selected["file"])
    return bounded(result, "targets", len(files), limit)
