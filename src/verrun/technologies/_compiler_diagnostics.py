"""Bounded, test-local compiler diagnostics. A call into production is never a local type proof."""
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class Diagnostic:
    path: str
    row: int
    column: int | None
    message: str

    def __str__(self):
        return f"{self.path}:{self.row}:{self.column}: {self.message}"


# Only complete compiler output can be used. Other output (even a second location
# or an unknown footer on stderr) disqualifies the whole record.
_TS = re.compile(r"(?:/[^:]+/candidate/)?(?P<path>[^:()]+\.[cm]?tsx?)"
                 r"(?P<place>\(\d+,\d+\)): error (?P<why>TS2322: Type '[a-z]+' is not assignable to type '[a-z]+'\.)")
_PY = re.compile(r'File "(?:/[^:]+/candidate/)?(?P<path>[^:"]+\.py)", line (?P<row>[1-9]\d{0,6})')
_PY_SAVED = re.compile(r"(?P<path>[^:]+\.py):(?P<place>\d+) (?P<why>SyntaxError|IndentationError|TabError)")


def other_diagnostics(streams):
    """Keep one location. Never persist the Python compiler's echo of a source line."""
    lines = []
    for stream in streams:
        for raw in stream.splitlines():
            if not raw.strip():
                continue
            if len(raw) > 600 or len(lines) == 4:
                return []
            lines.append(raw.strip())
    if len(lines) == 1 and _TS.fullmatch(lines[0]):
        return lines
    if (len(lines) == 4 and (where := _PY.fullmatch(lines[0])) and re.fullmatch(r"\^+", lines[2])
            and (kind := re.fullmatch(r"(SyntaxError|IndentationError|TabError): .+", lines[3]))):
        # py_compile strips initial indentation. Recompute the true column from the candidate below.
        return [f"{where['path']}:{where['row']} {kind[1]}"]
    return []


# A mismatched literal in an explicit local declaration is independent of the API under test.
# A mismatch on a method, assertion, import or callback could be a production defect instead.
_LITERAL = r'(?P<literal>"[^"\\$]*"|[0-9]+|true|false);?'
_JAVA = re.compile(r'(?:final )?(int|String|boolean) \w+\s*=\s*' + _LITERAL)
_KOTLIN = re.compile(r'(?:val|var) \w+\s*:\s*(Int|String|Boolean)\s*=\s*'
                     r'(?:if \([^()]+\) [^;]+ else )?' + _LITERAL)
_TYPESCRIPT = re.compile(r'(?:let|const|var) \w+\s*:\s*(number|string|boolean)\s*=\s*' + _LITERAL)


def _local_mismatch(path, source, column, why):
    stmt = source.lstrip()
    pattern = _JAVA if path.endswith(".java") else _KOTLIN if path.endswith(".kt") else _TYPESCRIPT
    hit = pattern.fullmatch(stmt.rstrip())
    if not hit or any(token in stmt for token in ("//", "/*")):
        return False
    start = len(source) - len(stmt)
    literal = hit["literal"]
    index = 0 if literal.startswith('"') else 1 if literal.isdigit() else 2
    expected = hit[1]
    if pattern is _JAVA:
        actual = ("String", "int", "boolean")[index]
        why = why.replace("java.lang.String", "String")
        messages = {f"incompatible types: {actual} cannot be converted to {expected}"}
    elif pattern is _KOTLIN:
        actual = ("String", "Int", "Boolean")[index]
        why = why.replace("'kotlin.", "'")
        messages = {f"Type mismatch: inferred type is {actual} but {expected} was expected",
                    f"Initializer type mismatch: expected '{expected}', actual '{actual}'",
                    f"Type mismatch: expected '{expected}', actual '{actual}'"}
    else:
        actual = ("string", "number", "boolean")[index]
        messages = {f"TS2322: Type '{actual}' is not assignable to type '{expected}'."}
        # tsc points at the declared name, unlike javac and kotlinc.
        return actual != expected and why in messages and column == start + stmt.index(" ") + 2
    return actual != expected and why in messages and column == start + hit.start("literal") + 1


def type_errors(record, path, text, *, profile, maven_location):
    """Require complete compiler locations, all in this file and within its actual source."""
    if profile != "maven":
        return False
    messages = (("incompatible types:",) if path.endswith(".java") else
                ("Type mismatch:", "Argument type mismatch:", "Return type mismatch:"))
    lines = text.splitlines()
    diagnostics = record["build_said"]
    if not 1 <= len(diagnostics) <= 8:
        return False
    for line in diagnostics:
        if not isinstance(line, str) or len(line) > 600:
            return False
        match = maven_location.fullmatch(line)
        if not match or match["path"] != path:
            return False
        row, column = map(int, re.findall(r"\d+", match["place"]))
        if not 1 <= row <= len(lines) or not 1 <= column <= len(lines[row - 1]) + 1:
            return False
        if not match["why"].startswith(messages):
            return False
    return True


def local_error(record, tests, *, profile, maven_location):
    """Match a complete compiler location with the actual approved text of a new test."""
    diagnostics = record.get("syntax_diagnostics")
    if not isinstance(diagnostics, list) or len(diagnostics) != 1:
        return None
    line = diagnostics[0]
    if not isinstance(line, str) or len(line) > 600:
        return None
    command = record["command"]
    program = Path(command[0]).name
    if profile == "maven":
        match = maven_location.fullmatch(line)
    elif profile == "gradle" and line.startswith("e: file://"):
        match = maven_location.fullmatch("[ERROR] " + line[3:])
    elif program == "tsc" or program in ("yarn", "pnpm", "npx") and command[1:2] == ["tsc"]:
        match = _TS.fullmatch(line)
    elif re.fullmatch(r"python(?:3(?:\.\d+)?)?", program) and command[1:3] == ["-m", "py_compile"]:
        match = _PY_SAVED.fullmatch(line)
    else:
        return None
    if not match or not (text := tests.get(match["path"])):
        return None
    path, why = match["path"], match["why"]
    if record.get("exit_code") != 1 and match.re is not _TS:
        return None
    if path.endswith(".py"):
        return Diagnostic(path, int(match["place"]), None, why)  # the trusted build profile verifies the column
    row, column = map(int, re.findall(r"\d+", match["place"]))
    lines = text.splitlines()
    if not 1 <= row <= len(lines) or any(token in text for token in ('"""', "/*", "\\u")):
        return None
    if match.re is _TS and "\x60" in text:
        return None
    source = lines[row - 1]
    if len(source) <= 600 and _local_mismatch(path, source, column, why):
        return Diagnostic(path, row, column, why)
    return None
