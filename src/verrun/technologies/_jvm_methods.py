"""Conventional JUnit declarations with an unambiguous logical report name."""
import re


TEST = re.compile(r"@(?:\w+\.)*(Test|RepeatedTest|ParameterizedTest)\b")
NON_CODE = re.compile(r'`[^`\r\n]+`|//[^\n]*|/\*.*?\*/|""".*?"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'', re.S)
ANNOTATION = re.compile(r"(@(?:\w+\.)*\w+)\s*\((?:[^()]|\([^()]*\))*\)")
CLASS = re.compile(r"\bclass\s+(\w+)")
METHOD = re.compile(r"\b(?:void|fun)\s+([^`\s(){};]+|`\d+`)\s*\(")
INTERNAL = re.compile(r"(?<![\w.@])internal\s+$")
SINGLE_PARAMETER = re.compile(r"\s*(?:@(?:\w+\.)*\w+\s+)*\w+\s*:\s*(?:\w+\.)*([A-Z]\w*)\s*\)")


def _declarations(text, owner, *, surefire, kotlin_module=""):
    """Follow brace scopes only for the file class and explicit @Nested children."""
    # Replace each quoted identifier with an index before interpreting braces,
    # annotations and quotes in the surrounding code. Restore only actual names.
    quoted = {}

    def mask(match):
        if not match[0].startswith("`"):
            return " "
        key = f"`{len(quoted)}`"
        quoted[key] = match[0][1:-1]
        return key

    code = ANNOTATION.sub(r"\1 ", NON_CODE.sub(mask, text))
    stack = []
    found = {}
    start = 0
    for token in re.finditer(r"[{};]", code):
        header = code[start:token.start()]
        start = token.end()
        parent = stack[-1] if stack else None
        child = None
        # Kotlin expression bodies can put several declarations between two braces.
        previous = 0
        for method in METHOD.finditer(header) if parent else ():
            prefix = header[previous:method.start()]
            previous = method.end()
            test = TEST.search(prefix)
            if not test or re.search(r"@(?:\w+\.)*JvmName\b", prefix):
                continue
            # Gradle can emit only display strings or invocation labels.
            if surefire or (test[1] == "Test" and not re.search(r"@(?:\w+\.)*DisplayName\b", prefix)):
                name = quoted.get(method[1], method[1])
                found[parent, name] = ()
                if kotlin_module and method[0].startswith("fun") and INTERNAL.search(prefix):
                    # Keep the report intact. Only an internal member can also be
                    # reported under the JVM name for this module.
                    mangled = name + "$" + kotlin_module.rsplit("/", 1)[-1].replace("-", "_")
                    parameter = SINGLE_PARAMETER.match(header, method.end()) if surefire else None
                    if not parameter and not re.match(r"\s*\)", header[method.end():]):
                        continue  # Never guess the signature of a parameterised or overloaded test.
                    signature = f"({parameter[1]})" if parameter else "()"
                    found[parent, name] = (mangled, mangled + signature)
        if token[0] == "}" and stack:
            stack.pop()
        if token[0] == "{":
            classes = CLASS.findall(header)
            if classes and not re.search(r"\babstract\b", header):
                if not stack and classes[-1] == owner.rpartition(".")[2]:
                    child = owner
                elif parent and re.search(r"@(?:\w+\.)*Nested\b", header):
                    child = parent + "$" + classes[-1]
            stack.append(child)
    return found


def declarations(text, owner, *, surefire):
    return set(_declarations(text, owner, surefire=surefire))


def integration_test_owners(text, suite_name, *, before=""):
    """Depart from the filename convention only when every test has a verifiable owner and name."""
    code = NON_CODE.sub(" ", text)
    names = {suite_name(name, code) or name for name in CLASS.findall(code)}
    methods = {owner: declarations(text, owner, surefire=False) for owner in names}
    count = len(TEST.findall(code))
    if count and sum(map(len, methods.values())) == count:
        owners = sorted(owner for owner, found in methods.items() if found)
        if before and len(owners) > 1:
            # Unchanged sibling classes still owe the baseline tests, but no new method.
            changed = [owner for owner in owners if methods[owner] - declarations(before, owner, surefire=False)]
            return changed or owners
        return owners
    return []


def additions(before, after, owner, report, *, kotlin_module):
    """New test declarations whose owner and method should be present in the report."""
    surefire = "/surefire-reports/" in report or "/failsafe-reports/" in report
    old = declarations(before, owner, surefire=surefire)
    current = _declarations(after, owner, surefire=surefire, kotlin_module=kotlin_module)
    for parent, name in sorted(current.keys() - old):
        # A literal dollar sign in a different declaration belongs to that test.
        aliases = current[parent, name]
        if any((parent, alias) in current for alias in aliases):
            aliases = ()
        yield parent, name, aliases
