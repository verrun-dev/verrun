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


_EMPTY = re.compile(
    r"\[ERROR\] Failed to execute goal org\.apache\.maven\.plugins:maven-surefire-plugin:[\w.-]+:test "
    r"(?:\([\w.-]+\) )?on project ([A-Za-z0-9_][A-Za-z0-9_.-]{0,127}): No tests were executed! "
    r"\(Set -DfailIfNoTests=false to ignore this error\.\)(?: -> \[Help \d+\])?")


def empty_project(streams, *, envelope):
    """A single Surefire error. The caller must still prove it belongs to a dependency."""
    failed = None
    for line in diagnostic_lines(streams):
        if not failed and (hit := _EMPTY.fullmatch(line)):
            failed = hit[1]
        elif failed and line in {"[ERROR] After correcting the problems, you can resume the build with the command",
                                 f"[ERROR] mvn <args> -rf :{failed}"}:
            continue
        elif not (line == "[ERROR]" or line.startswith(("[ERROR] To see ", "[ERROR] Re-run Maven ",
                                                       "[ERROR] For more information", "[ERROR] [Help "))
                  and envelope.fullmatch(line)):
            return None
    return failed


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


_GRADLE_TASK = re.compile(r"((?::[\w.-]+)*):compile(Java|Kotlin)")
_GRADLE_TEST_TASK = re.compile(r"((?::[\w.-]+)*):compileTest(Kotlin)")
_JAVAC = re.compile(r"(/[^:]+\.java):[1-9]\d*: error: .+")
_KOTLINC = re.compile(r"e: file://(/[^:]+\.kt):[1-9]\d*:[1-9]\d* .+")


def gradle_locations(text):
    """For the correction prompt only. A location alone cannot authorize correction."""
    return [line for raw in text.splitlines() if len(raw) <= 600 and (line := raw.strip())
            and (_JAVAC.fullmatch(line) or _KOTLINC.fullmatch(line))]


def _javac_errors(lines, paths):
    """Every reported error must have a location, the source echo and a caret."""
    if not lines:
        return False
    count = 0
    pending = iter(lines[:-1])
    for line in pending:
        if count and line.startswith(("symbol: ", "location: ", "required: ", "found: ", "reason: ")):
            continue
        hit = _JAVAC.fullmatch(line)
        if not hit or hit[1] not in paths or not next(pending, "") or next(pending, "") != "^":
            return False
        count += 1
    return count > 0 and lines[-1] == f"{count} error" + ("s" if count > 1 else "")


def _gradle_failure(streams, pattern):
    """Require a sole failed compile task, its own diagnostics and a complete Gradle footer."""
    out, err = streams
    failed = re.findall(r"^> Task (\S+) FAILED[ \t]*$", out, re.M)
    if len(failed) != 1 or not (task := pattern.fullmatch(failed[0])):
        return None
    if any(line.strip() and not line.startswith((
            "> Task ", "Welcome to Gradle ", "Here are the highlights", " - ", "For more details see ",
            "To honour the JVM settings ", "Daemon will be stopped ", "[Incubating] Problems report "))
            and not re.fullmatch(r"\d+ actionable tasks?: .+", line) for line in out.splitlines()):
        return None
    diagnostic, _, failure = err.partition("FAILURE: Build failed with an exception.")
    reason, _, advice = failure.partition("* Try:")
    if not re.fullmatch(r"(?:> (?:Run with |Check your code |Get more help )[^\n]+\n)+\s*"
                        r"BUILD FAILED in [\d.hms ]+", advice.strip()):
        return None
    lines = [line.strip() for line in diagnostic.splitlines() if line.strip()]
    details = [line.strip() for line in reason.splitlines() if line.strip()]
    if (not lines or any(len(line) > 600 for line in lines) or len(details) < 3
            or details[0] != "* What went wrong:" or not re.fullmatch(
                rf"Execution failed for task '{re.escape(task[0])}'(?: \(registered by [^()]+\))?\.", details[1])):
        return None
    module = task[1].lstrip(":").replace(":", "/")
    if task[2] == "Kotlin" and details[2:] != [
            "> A failure occurred while executing org.jetbrains.kotlin.compilerRunner.btapi.BuildToolsApiCompilationWork",
            "> Compilation error. See log for more details"]:
        return None
    return module + "/" if module else "", task[2], lines, details


def gradle_compile_failure(streams, root, changed):
    """Recognise only complete plain Gradle failures with the conventional module path."""
    if not (failure := _gradle_failure(streams, _GRADLE_TASK)):
        return False
    module, language, lines, details = failure
    prefix = module + f"src/main/{language.lower()}/"
    paths = {str(root / name) for name in changed if name.startswith(prefix)}
    if language == "Java":
        return (details[2] == "> Compilation failed; see the compiler output below."
                and details[3:] == lines and _javac_errors(lines, paths))
    return all((hit := _KOTLINC.fullmatch(line)) and hit[1] in paths for line in lines)


def gradle_test_diagnostics(streams):
    """The declared module and its test root must agree with the compiler location."""
    if len(streams) == 2 and (failure := _gradle_failure(streams, _GRADLE_TEST_TASK)):
        module, _, lines, _ = failure
        if len(lines) == 1 and (hit := _KOTLINC.fullmatch(lines[0])):
            if hit[1].rpartition("/candidate/")[2].startswith(module + "src/test/kotlin/"):
                return lines
    return []
