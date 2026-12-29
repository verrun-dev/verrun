"""Recognise compiler diagnostics that agree with the supplied JVM sources."""
import re


_PARSER_HINTS = {
    "Expecting member declaration": "expected a member declaration",
    "Expecting a top level declaration": "expected a top-level declaration",
    "Expecting an element": "expected an element",
    "Expecting an expression": "expected an expression",
    "';' expected": "missing semicolon",
    "')' expected": "missing closing parenthesis",
    "Expecting ')'": "missing closing parenthesis",
    "Expecting '}'": "missing closing brace",
    "reached end of file while parsing": "unexpected end of file",
}


def red_diagnostic(streams, files, *, location, gradle):
    """Offer advice only. Never copy log prose or treat this as evidence of a test failure."""
    for stream in streams:
        for raw in stream.splitlines():
            if len(raw) > 600:
                continue
            line = raw.strip()
            if gradle and line.startswith("e: "):
                line = "[ERROR] " + line[3:]
            hit = location.fullmatch(line)
            if not hit or hit["path"] not in files:
                continue
            row, column = re.findall(r"\d+", hit["place"])
            if not all(re.fullmatch("[1-9][0-9]{0,6}", n) for n in (row, column)):
                continue
            where = f"{hit['path']}:{row}:{column}"
            if hit["why"] in _PARSER_HINTS:
                return f"Test syntax error at {where} ({_PARSER_HINTS[hit['why']]})."
            if hit["path"].endswith(".kt") and re.fullmatch(
                    r"Unresolved reference(?: '[A-Za-z_][A-Za-z_0-9]*'|: [A-Za-z_][A-Za-z_0-9]*)", hit["why"]):
                return f"Unresolved Kotlin reference at {where}. Check the API available before the change."
    return None


_COMPILE_GOAL = re.compile(
    r"\[ERROR\] Failed to execute goal (?:org\.jetbrains\.kotlin:kotlin-maven-plugin|"
    r"org\.apache\.maven\.plugins:maven-compiler-plugin):[\w.-]+:compile "
    r"(?:\([^)]+\) )?on project \S+: Compilation (?:failure|error):?(?: Compilation failure:)?")
_PRODUCTION_LOCATION = re.compile(
    r"\[ERROR\] (?:file://)?(?P<path>[^:]+\.(?:kt|java)): ?"
    r"(?:\[\d+, ?\d+\]|\(\d+, ?\d+\)|\d+:\d+) .+")


def production_compile_failure(streams, root, changed, *, envelope):
    """Match a production compile goal and every diagnostic, never just the clipped summary."""
    paths = {str(root / path) for path in changed if re.search(r"(?:^|/)src/main/(?:java|kotlin)/", path)}
    found = goal = False
    for line in diagnostic_lines(streams):
        if len(line) > 600:
            return False
        if not goal and _COMPILE_GOAL.fullmatch(line):
            goal = True
        elif not line.startswith("[ERROR] Failed to execute goal ") and envelope.fullmatch(line):
            continue
        elif (hit := _PRODUCTION_LOCATION.fullmatch(line)) and hit["path"] in paths:
            found = True
        else:
            return False
    return found and goal


def diagnostic_lines(streams):
    """Exclude ordinary Maven framing, retaining unexpected output on either stream."""
    for stream in streams:
        for raw in stream.splitlines():
            line = " ".join(raw.split())
            if not line or line in {"[INFO]", "[WARNING]"}:
                continue
            if line.startswith(("[INFO] ", "[WARNING] ", "Picked up JAVA_TOOL_OPTIONS:",
                                "OpenJDK 64-Bit Server VM warning: Sharing is only supported")):
                continue
            yield line


def syntax_diagnostics(streams, *, envelope, location):
    """Keep only complete, bounded parser locations. Do not trust the clipped display summary."""
    locations = {}
    for line in diagnostic_lines(streams):
        if envelope.fullmatch(line):
            continue
        if len(line) > 600 or not location.fullmatch(line):
            return []
        locations[line] = None
        if len(locations) > 8:
            return []
    return list(locations)


def matches_test_source(diagnostics, tests, *, envelope, location):
    """All visible diagnostics must agree with a parser error in the supplied new test files."""
    found = False
    for line in diagnostics:
        if envelope.fullmatch(line):
            continue
        error = location.fullmatch(line)
        if not error or error["path"] not in tests:
            return False
        text = tests[error["path"]]
        lines = text.splitlines()
        row, column = map(int, re.findall(r"\d+", error["place"]))
        if not 1 <= row <= len(lines) or not 1 <= column <= len(lines[row - 1]) + 1:
            return False
        why = error["why"]
        if why == "';' expected" and error["path"].endswith(".java"):
            source = lines[row - 1]
            # A line ending in ')' can continue on the next line. Require a closing brace in code.
            if any(token in text for token in ('"""', "/*", "\\u")) or "//" in source:
                return False
            if not source[:column - 1].rstrip().endswith(")") or source[column - 1:].strip() != "}":
                return False
        else:
            # Do not use delimiters inside comments or strings as corroboration.
            if error["path"].endswith(".kt"):
                text = re.sub(r"`[^`\r\n]+`", "identifier", text)
            if any(token in text for token in ('"""', "/*", "`", "\\u")):
                return False
            code = re.sub(r'//[^\n]*|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'', "", text)
            if '"' in code or "'" in code:
                return False
            if not any(why in (f"Expecting '{end}'", f"'{end}' expected") and code.count(start) > code.count(end)
                       for start, end in ("()", "[]", "{}")):
                return False
        found = True
    return found
