"""Conservative source conventions for JUnit setup proposals. GREEN still verifies reports."""
from collections import defaultdict
import json
from pathlib import PurePosixPath
import re

from verrun.proposal_common import CUT, array

MAX_SOURCES = 64
ROOT = re.compile(r"(?:(?P<module>[^/]+)/)?src/test/(?:java|kotlin)/")
PACKAGE = re.compile(r"^[ \t]*package[ \t]+([\w.]+)[ \t]*;?[ \t]*$", re.M)
DECLARATION = re.compile(r"\b(class|object|interface|enum)\s+(\w+)")
TEST = re.compile(r"@(?:[\w.]+\.)?(?:Test|RepeatedTest|ParameterizedTest)\b")


def follows_convention(name, root, read):
    path = PurePosixPath(name[len(root) + 1:])
    if not path.parent.parts or not all(part.isidentifier() for part in (*path.parent.parts, path.stem)):
        return False
    try:
        text = read(name)
    except (OSError, UnicodeError):
        return False
    if not text or CUT.search(text) or '"""' in text or "/*" in text:
        return False
    # Match declarations, never examples in line comments or ordinary strings.
    code = re.sub(r'//[^\n]*|"(?:[^"\\\n]|\\.)*"', "", text)
    return (not re.search(r"\babstract\b", code) and PACKAGE.findall(code) == [".".join(path.parent.parts)]
            and DECLARATION.findall(code) == [("class", path.stem)] and TEST.search(code) is not None)


def class_rules(tests, inventory, read, check, units):
    """Only infer a rule if every tracked file it would cover is readable and consistent."""
    groups = defaultdict(list)
    for name in inventory:
        match = ROOT.match(name)
        if not match or (module := match["module"] or "") not in units:
            continue
        suffix = re.search(r"Tests?\.(?:java|kt)$", name)
        if suffix:
            groups[module, match[0].rstrip("/"), suffix[0]].append(name)

    remaining = MAX_SOURCES
    readable = set(tests)
    rules = defaultdict(list)
    for (module, root, suffix), paths in sorted(groups.items()):
        if len(paths) > remaining or not readable.issuperset(paths):
            continue
        if any(PurePosixPath(path).name.startswith("IT") for path in paths):
            continue
        remaining -= len(paths)
        if all(follows_convention(path, root, read) for path in sorted(paths)):
            rules[module, root].append(suffix)
    lines = []
    for (module, root), suffixes in rules.items():
        lines.extend(["[[quality.test_classes]]", f"root = {json.dumps(root)}",
                      *([f"module = {json.dumps(module)}"] if module else []),
                      f"suffixes = {array(suffixes)}", f"check = {json.dumps(check)}",
                      f"report = {json.dumps(units[module])}", ""])
    covered = sum(map(len, rules.values()))
    note = f". Review test_classes ({covered}/{len(groups)} naming patterns confirmed)" if groups else ""
    if covered < len(groups):
        note += ". Add rules manually for unconfirmed conventions"
    return lines, note
