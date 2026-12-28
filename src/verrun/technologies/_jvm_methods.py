"""Conventional JUnit declarations with an unambiguous logical report name."""
import re


TEST = re.compile(r"@(?:\w+\.)*(Test|RepeatedTest|ParameterizedTest)\b")
NON_CODE = re.compile(r'`[^`\r\n]+`|//[^\n]*|/\*.*?\*/|""".*?"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'', re.S)
ANNOTATION = re.compile(r"(@(?:\w+\.)*\w+)\s*\((?:[^()]|\([^()]*\))*\)")
CLASS = re.compile(r"\bclass\s+(\w+)")
METHOD = re.compile(r"\b(?:void|fun)\s+([^`\s(){};]+|`\d+`)\s*\(")


def declarations(text, owner, *, surefire):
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
    found = set()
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
                found.add((parent, quoted.get(method[1], method[1])))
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


def additions(before, after, owner, report):
    """New test declarations whose owner and method should be present in the report."""
    surefire = "/surefire-reports/" in report or "/failsafe-reports/" in report
    old = declarations(before, owner, surefire=surefire)
    current = declarations(after, owner, surefire=surefire)
    return sorted(current - old)
