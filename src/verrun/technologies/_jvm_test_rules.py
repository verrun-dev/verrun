"""Conservative JUnit source conventions for setup and test-writer additions."""
from collections import Counter, defaultdict
from itertools import zip_longest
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
# Input sources or display labels outside the extracted method can change the cases under a stable count. Such
# transfers need independent review outside this path.
UNSTABLE = re.compile(r"@(?:\w+\.)*(ParameterizedTest|TestFactory|TestTemplate|DisplayName)\b")
# Blanks at the end of a line, except in raw text, where they are part of a Kotlin value.
LINE_END = re.compile(r'(""".*?""")|[ \t\r]+$', re.S | re.M)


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


def _fixture(text, bodies, owner, target="<owner>.<owner>"):
    """The code around some test methods, with the package and outer class that the approved move gives it.

    Without a target it can be compared before and after the move."""
    for body in bodies:
        before, _, after = text.partition(body)
        # A split may remove whole declaration lines, leaving a different number of tests.
        start = before.rfind("\n") + 1
        if not before[start:].strip() and after.startswith("\n"):
            before, after = before[:start], after[1:]
        text = before + after
    code = NON_CODE.sub(lambda m: " " * len(m[0]), text)
    (package, _, name), (new_package, _, new_name) = owner.rpartition("."), target.rpartition(".")
    spans = []
    if (match := PACKAGE.search(code)) and match[1] == package:
        spans.append((*match.span(1), new_package))
    classes = [(*m.span(2), new_name) for m in DECLARATION.finditer(code) if m[1] == "class" and m[2] == name]
    if len(classes) == 1:
        spans.extend(classes)
    # Preserve exact imports, annotations, string literals, helpers and setup.
    for start, end, new in sorted(spans, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def tidy(text):
    """The text without the blanks that git diff --check refuses in a new file. No exact copy with them can pass."""
    return LINE_END.sub(lambda match: match[1] or "", text).rstrip("\n") + "\n"


def _comparable(text):
    text = tidy(text)
    package = PACKAGE.search(NON_CODE.sub(lambda m: " " * len(m[0]), text))
    return (text[:package.start(1)] + text[package.end(1):] if package else text).split("\n")


def first_difference(original, copy):
    """The first line where a copied source differs, or None. Its package name may differ, and blanks at line ends."""
    lines = zip_longest(_comparable(original), _comparable(copy))
    return next((number for number, (old, new) in enumerate(lines, 1) if old != new), None)


def only_lacks_lines(original, copy):
    """Whether a copied source can become the original with new lines alone. A writer can add no more to a test file."""
    rest = iter(_comparable(original))
    return all(line in rest for line in _comparable(copy))


def follow_tests(path, text):
    """Index the test declarations by source owner and method, each with the code around them.

    A file where a move cannot follow every test gives no index, but the reason: a line and a name, never the code."""
    text = tidy(text)
    code = NON_CODE.sub(lambda m: " " * len(m[0]), text)
    package = PACKAGE.search(code)
    owner = (package[1] + "." if package else "") + PurePosixPath(path).stem
    indexed = {}
    methods = declarations(text, owner, surefire=True)

    def unclear(offset, reason):
        line = text.count("\n", 0, offset) + 1
        return {}, f"line {line} {reason}"

    if found := UNSTABLE.search(code):
        return unclear(found.start(), f"has @{found[1]}")
    for body in _test_bodies(text):
        at = text.index(body)
        masked = NON_CODE.sub(lambda m: m[0] if m[0].startswith("`") else " ", body)
        signature = re.search(r"\b(?:void|fun)\s+(`[^`]+`|\w+)\s*\(", masked)
        if not signature:
            return unclear(at, "has a test method without an ordinary signature")
        name = signature[1].strip("`")
        keys = [key for key in methods if key[1] == name]
        if not keys:
            return unclear(at, f"has {name} outside the test class of the file")
        if len(keys) != 1 or keys[0] in indexed or text.count(body) != 1:
            return unclear(at, f"has {name}, and another test method has the same name")
        if path.endswith(".kt"):
            tail = NON_CODE.sub(lambda m: " " if m[0].startswith("/") else m[0], text.partition(body)[2])
            if not re.match(r"\s*(?:[@}]|private\s+fun\b)", tail):
                return unclear(at, f"has {name}, and the code after it is neither annotated nor a private function")
        indexed[keys[0]] = body
    if indexed.keys() != methods or not indexed:
        return {}, "not every test method can be found" if methods else "it has no test methods"
    fixture = _fixture(text, indexed.values(), owner)
    return {key: (body, fixture) for key, body in indexed.items()}, None


def transferred_methods(path, text):
    """Index intact, unambiguous test declarations by their source owner and method."""
    return follow_tests(path, text)[0]


def moved_text(text, leaving, owner, target):
    """The text of a moved test file: a new package and class, and the test methods that go elsewhere are gone."""
    return _fixture(tidy(text), leaving, owner, target)
