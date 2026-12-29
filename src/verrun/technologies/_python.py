"""Shared Python syntax and layout recognition for unittest and pytest."""
import ast
import sys

from verrun.proposal_common import CUT


def auxiliary_tests(names, folder, sources):
    """A Python tooling directory alone is not a build for a JVM application.

    Require the root build, a source set and its own build descriptor. An incidental
    POM or a Kotlin example alone must not hide a Python project.
    """
    # The Python adapters currently classify a whole top-level directory as tests.
    # Never offer that layout when it would swallow a nested application's source.
    if (any(name.startswith((folder + "/tests/", folder + "/test/")) for name in names)
            and any(name.startswith(folder + "/src/") and name.endswith(".py") for name in names)):
        return f"Python sources and tests under {folder}/ need separate directories in the configuration"
    tools = {"scripts", "tools", "tooling"}
    if "src" in sources or (folder not in tools and not set(sources) <= tools):
        return None
    files = set(names)
    gradle = {"build.gradle", "build.gradle.kts"}
    builds = (gradle if files.intersection(gradle) else set()) | (files & {"pom.xml"})
    if not builds:
        return None
    for name in names:
        prefix, marker, path = name.rpartition("src/main/")
        if not marker or (prefix and not prefix.endswith("/")) or not path.endswith((".kt", ".java")):
            continue
        if any(prefix + build in files for build in builds):
            return (f"Python tests in {folder}/ do not verify the Kotlin or Java application "
                    "built from the repository root")
    return None


def parse(text):
    """The parsed module, or None when the text is not Python. Only parsed code counts as evidence."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None


def imports(tree, package):
    """True when code anywhere in tree imports package, or a module inside it, by its absolute name."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(item.name.split(".")[0] == package for item in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").split(".")[0] == package:
            return True
    return False


def _definition(node):
    """A function body is not executed on import. Its decorators, defaults and annotations can be."""
    if isinstance(node, ast.ClassDef):
        if node.bases or node.keywords:
            return False
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if not isinstance(target, ast.Name) or target.id != "dataclass":
                return False
            if isinstance(decorator, ast.Call) and (decorator.args or any(
                    not isinstance(arg.value, ast.Constant) for arg in decorator.keywords)):
                return False
        for field in node.body:
            if isinstance(field, ast.Expr) and isinstance(field.value, ast.Constant):
                continue
            if not isinstance(field, ast.AnnAssign) or not isinstance(field.target, ast.Name):
                return False
        expressions = node.body
    else:
        if node.decorator_list:
            return False
        expressions = [node.args] + ([node.returns] if node.returns else [])
    return not any(isinstance(part, (ast.Call, ast.NamedExpr, ast.comprehension))
                   for expr in expressions for part in ast.walk(expr))


def _constant(node, records):
    """Only simple constants, regular expressions and instances of local data classes at module level."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    if any(not isinstance(t, ast.Name) or not t.id.isupper() for t in targets):
        return False
    for item in ast.walk(node):
        if isinstance(item, (ast.NamedExpr, ast.Lambda, ast.comprehension)):
            return False
        if isinstance(item, ast.Call):
            fn = item.func
            if isinstance(fn, ast.Name) and fn.id in records:
                continue
            if not (isinstance(fn, ast.Attribute) and fn.attr == "compile"
                    and isinstance(fn.value, ast.Name) and fn.value.id == "re"):
                return False
    return True


def _ordinary_module(text):
    """Recognise a conservative subset of source definitions without importing or executing project code."""
    if not text or CUT.search(text) or (tree := parse(text)) is None:
        return False
    if imports(tree, "pytest") or imports(tree, "unittest"):
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name.startswith(("test", "Test", "pytest_", "__")) or node.name == "load_tests":
                return False
            if not _definition(node):
                return False
        if isinstance(node, ast.ImportFrom) and (node.level or node.module.split(".")[0] not in sys.stdlib_module_names):
            return False  # a re-exported test case can have any name
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] not in sys.stdlib_module_names for a in node.names):
            return False
        if isinstance(node, ast.alias):
            name = node.asname or node.name
            if node.name == "*" or name.startswith(("test", "Test", "pytest_")) or name == "load_tests":
                return False
        if isinstance(node, ast.Name) and node.id in {"globals", "locals", "exec", "eval", "setattr", "__import__"}:
            return False
    records = set()
    defined = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if isinstance(node, ast.ClassDef) and node.decorator_list:
                records.add(node.name)
            defined = True
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and _constant(node, records):
            continue
        else:
            return False  # module-level loops, registrations and conditional definitions
    return defined


def test_layout(candidates, read, tracked, *, custom_collection=False):
    """Disambiguate only test/ or tests/ alongside src/. Every exception must be accounted for."""
    folders = {name.partition("/")[0] for name in candidates}
    if folders not in ({"src", "test"}, {"src", "tests"}):
        return candidates, []
    sources = [name for name in candidates if name.startswith("src/")]
    if custom_collection or len(sources) > 20:
        return [], []  # never infer the rest from a sample
    if tracked is not None:
        known = set(candidates)
        for name in tracked:
            base = name.rsplit("/", 1)[-1]
            if (name not in known and name.startswith("src/") and base.endswith(".py")
                    and (base.startswith("test_") or base.endswith("_test.py"))):
                return [], []  # includes files outside the readable inventory
    for name in sources:
        parents = name.lower().split("/")[1:-1]
        if (not name.isprintable() or any(part.startswith("test") or part.endswith("_tests") for part in parents)
                or not _ordinary_module(read(name))):
            return [], []
    tests = [name for name in candidates if not name.startswith("src/")]
    return tests, [f"Production modules with test filenames under src/: {', '.join(sources)}"]
