"""Conservative JUnit source conventions for setup and test-writer additions."""
from collections import Counter, defaultdict
import json
from pathlib import PurePosixPath
import re

from verrun.proposal_common import CUT, array
from verrun.technologies._jvm_methods import NON_CODE, declarations

MAX_SOURCES = 64
ROOT = re.compile(r"(?:(?P<module>[^/]+(?:/[^/]+)*)/)?src/test/(?:java|kotlin)/")
PACKAGE = re.compile(r"^[ \t]*package[ \t]+([\w.]+)[ \t]*;?[ \t]*$", re.M)
DECLARATION = re.compile(r"\b(class|object|interface|enum)\s+(\w+)")
TEST = re.compile(r"@(?:[\w.]+\.)?(?:Test|RepeatedTest|ParameterizedTest)\b")


JUNIT_METHOD = re.compile(r"@(?:\w+\.)*(?:Test|RepeatedTest|ParameterizedTest|TestFactory|TestTemplate)\b")


def _test_bodies(text):
    """Compare original spans, not line-diff positions that can shift between similar methods."""
    def mask(match):
        # Keep offsets stable. A literal can itself be a Kotlin expression body.
        return (" " if match[0].startswith("/") else "x") * len(match[0])

    code = NON_CODE.sub(mask, text)
    tokens = re.compile(r"[()[\]{};=\n]")
    for marker in JUNIT_METHOD.finditer(code):
        depth, body, expression = 0, False, None
        for token in tokens.finditer(code, marker.end()):
            ch = token[0]
            if ch in "([{":
                if not depth and ch == "{":
                    body = True
                depth += 1
            elif ch in ")]}":
                if not depth:
                    break
                depth -= 1
                if body and not depth:
                    yield text[marker.start():token.end()]
                    break
            elif not depth and ch == "=":
                expression = token.end()
            elif not depth and ch == ";":
                yield text[marker.start():token.end()]
                break
            elif not depth and expression and ch == "\n" and code[expression:token.start()].strip():
                yield text[marker.start():token.start()]
                break


def inserted_in_test(path, before, after):
    """Return a refusal for a writer insertion. Approved replacements have a separate route."""
    if before and Counter(_test_bodies(before)) - Counter(_test_bodies(after)):
        return (f"Existing JVM test methods must stay intact in {path}. Add a separate test "
                "or request an approved test update.")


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


def transferred_methods(path, text):
    """Index intact, unambiguous test declarations by their source owner and method."""

    code = NON_CODE.sub(" ", text)
    package = PACKAGE.search(code)
    owner = (package[1] + "." if package else "") + PurePosixPath(path).stem
    indexed = {}
    methods = declarations(text, owner, surefire=True)
    # Input sources or display labels outside the extracted method can change the cases
    # under a stable count. Such transfers need independent review outside this path.
    if re.search(r"@(?:\w+\.)*(?:ParameterizedTest|TestFactory|TestTemplate|DisplayName)\b", code):
        return {}
    for body in _test_bodies(text):
        masked = NON_CODE.sub(lambda m: m[0] if m[0].startswith("`") else " ", body)
        signature = re.search(r"\b(?:void|fun)\s+(`[^`]+`|\w+)\s*\(", masked)
        if not signature:
            return {}
        name = signature[1].strip("`")
        keys = [key for key in methods if key[1] == name]
        if len(keys) != 1 or keys[0] in indexed or text.count(body) != 1:
            return {}
        if path.endswith(".kt"):
            tail = NON_CODE.sub(lambda m: " " if m[0].startswith("/") else m[0], text.partition(body)[2])
            if not re.match(r"\s*(?:[@}]|private\s+fun\b)", tail):
                return {}
        indexed[keys[0]] = body
    if indexed.keys() != methods:
        return {}
    # An identical test can silently change meaning if a helper, field, import or setup method changes.
    # Retain the surrounding source independently of how many tests move to each destination.
    fixture = text
    for body in indexed.values():
        before, _, after = fixture.partition(body)
        # Splitting a class may remove whole declaration lines. Keep all non-test code verbatim.
        start = before.rfind("\n") + 1
        if not before[start:].strip() and after.startswith("\n"):
            before, after = before[:start], after[1:]
        fixture = before + after
    return {key: (body, fixture) for key, body in indexed.items()}
