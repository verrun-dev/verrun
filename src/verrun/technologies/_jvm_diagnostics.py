"""Recognise compiler diagnostics that agree with the supplied JVM test sources."""
import re


def syntax_diagnostics(streams, *, envelope, location):
    """Keep only complete, bounded parser locations. Do not trust the clipped display summary."""
    locations = {}
    for stream in streams:
        for raw in stream.splitlines():
            line = " ".join(raw.split())
            if not line or line in {"[INFO]", "[WARNING]"}:
                continue
            if line.startswith(("[INFO] ", "[WARNING] ", "Picked up JAVA_TOOL_OPTIONS:",
                                "OpenJDK 64-Bit Server VM warning: Sharing is only supported")):
                continue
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
