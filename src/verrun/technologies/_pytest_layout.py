"""Static workspace selection for projects with pytest files at the repository root."""
import ast
from dataclasses import dataclass
import keyword

from verrun.proposal_common import CUT, existing
from verrun.technologies._python import auxiliary_tests, parse
from verrun.technologies._python_discovery import _fixtures


@dataclass(frozen=True)
class Layout:
    folder: str
    production: list[str]
    modules: list[str]
    root_tests: list[str]


_EXAMPLES = ("Check that pytest can discover the files, for example calc.py with test_calc.py "
             "or src/calc.py with tests/test_calc.py. For custom discovery, review the check settings manually")


def _test_module(name, files):
    """Default pytest imports only include the contiguous package parents."""
    folder, _, module = name.removesuffix(".py").rpartition("/")
    while folder and folder + "/__init__.py" in files:
        folder, _, package = folder.rpartition("/")
        if not package.isidentifier():
            break
        module = package + "." + module
    return module


def _has_test(tree):
    fixtures = _fixtures(tree)
    scopes = [("", tree)]
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            if not any(isinstance(fn, ast.FunctionDef) and fn.name in {"__init__", "__new__"} for fn in node.body):
                scopes.append((node.name, node))
    return any(isinstance(fn, ast.FunctionDef) and fn.name.startswith("test_")
               and (owner, fn.name) not in fixtures for owner, scope in scopes for fn in scope.body)


def _custom_collection(node):
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        return node.id in {"__test__", "collect_ignore", "collect_ignore_glob", "pytest_plugins", "pytestmark"}
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
        return node.attr == "__test__"
    return isinstance(node, ast.FunctionDef) and node.name.startswith("pytest_")


def _collection_problem(names, tests, read):
    configs = [name for name in names if name.rpartition("/")[2] == "conftest.py"]
    if len(tests) + len(configs) > 40:
        return "too many files for automatic root discovery"
    files = set(names)
    if len({_test_module(name, files) for name in tests}) != len(tests):
        return "multiple tests have the same pytest module name"
    for name in [*tests, *configs]:
        text = read(name)
        if text is None or CUT.search(text) or (tree := parse(text)) is None:
            return f"cannot inspect {name} completely"
        if any(map(_custom_collection, ast.walk(tree))):
            return f"custom pytest collection in {name}"
        if name in tests and not _has_test(tree):
            return f"cannot distinguish tests from production code in {name}"
    return None


def project_layout(root, names, tests, tracked, read, custom):
    """Keep root inputs exact. Only directories can become workspace prefixes."""
    roots = sorted(name for name in tests if "/" not in name)
    folders = {name.partition("/")[0] for name in tests if "/" in name}
    refusal = "its pytest tests are not in one folder at the top of the repository"
    if len(folders) > 1:
        return refusal
    folder = next(iter(folders), "")
    if roots and folder not in ("", "test", "tests"):
        return f"cannot combine root tests with {folder}/. {_EXAMPLES}"
    support = {"setup.py", "conftest.py", "noxfile.py", "fabfile.py"}
    sources = [name for name in names if name.endswith(".py") and name not in support
               and not name.startswith(folder + "/") and name not in roots]
    modules = sorted(name for name in sources if "/" not in name)
    tops = sorted({name.partition("/")[0] for name in sources if "/" in name})
    if not tops and not modules:
        return refusal if roots else "its pytest project has no separate Python source folder"
    inventory = set(names) | set(tracked or ())
    if any(name.startswith("build/") for name in inventory):
        return "it keeps files in build/, where the test reports would be written"
    if modules or roots:
        if any(name.endswith(("/conftest.py", "/setup.py")) for name in sources):
            return f"test support or build metadata would be writable as production code. {_EXAMPLES}"
        if any(path.endswith(".py") for path in inventory.difference(names)):
            return f"some Python files are outside the readable inventory. {_EXAMPLES}"
        if any(not name[:-3].isidentifier() or keyword.iskeyword(name[:-3]) for name in modules + roots):
            return f"Python files at the root need importable module names. {_EXAMPLES}"
        if {"pytest.py", "__init__.py", "sitecustomize.py", "usercustomize.py"}.intersection(modules) or "pytest" in tops:
            return f"root modules may change the test runner's import path. {_EXAMPLES}"
        if "src" in tops and len(tops) != 1:
            return f"cannot infer which modules outside src/ are part of the application. {_EXAMPLES}"
        selected = modules + roots
        if existing(root, selected) != selected:
            return f"a root Python file is missing or is a symbolic link. {_EXAMPLES}"
    if roots:
        if custom:
            return f"root tests use custom pytest collection settings. {_EXAMPLES}"
        if reason := _collection_problem(names, tests, read):
            return f"{reason}. {_EXAMPLES}"
    if reason := auxiliary_tests(names, folder or ".", tops):
        return reason
    return Layout(folder, ["src"] if "src" in tops else tops, modules, roots)
