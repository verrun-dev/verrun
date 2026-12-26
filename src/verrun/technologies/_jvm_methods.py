"""Conventional JUnit declarations with an unambiguous logical report name."""
import re


TEST = re.compile(r"@(?:\w+\.)*(Test|RepeatedTest|ParameterizedTest)\b")
NON_CODE = re.compile(r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'', re.S)
ANNOTATION = re.compile(r"(@(?:\w+\.)*\w+)\s*\((?:[^()]|\([^()]*\))*\)")
CLASS = re.compile(r"\bclass\s+(\w+)")
METHOD = re.compile(r"\b(?:void|fun)\s+([A-Za-z_][\w$]*|`[\w ]+`)\s*\(")


def declarations(text, owner, *, surefire):
    """Follow brace scopes only for the file class and explicit @Nested children."""
    code = ANNOTATION.sub(r"\1 ", NON_CODE.sub(" ", text))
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
                found.add((parent, method[1].strip("`")))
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


def integration_test_owners(text, suite_name):
    """Depart from the filename convention only when every test has a verifiable owner and name."""
    code = NON_CODE.sub(" ", text)
    names = {suite_name(name, code) or name for name in CLASS.findall(code)}
    methods = {owner: declarations(text, owner, surefire=False) for owner in names}
    count = len(TEST.findall(code))
    if count and sum(map(len, methods.values())) == count:
        return sorted(owner for owner, found in methods.items() if found)
    return []


def additions(before, after, owner, report):
    """Yield exact owners, safe display labels and acceptable logical inventory names."""
    surefire = "/surefire-reports/" in report or "/failsafe-reports/" in report
    old = declarations(before, owner, surefire=surefire)
    current = declarations(after, owner, surefire=surefire)
    for declaring, name in sorted(current - old):
        # MethodId keeps non-identifier backtick names verbatim, including Gradle's parentheses.
        if re.fullmatch(r"[A-Za-z_][\w$]*", name):
            yield declaring, name, (name,)
        else:
            yield declaring, "<backtick method>", (name, name + "()")
