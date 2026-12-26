"""Discovery for proposal modules shipped in this regular package."""
import ast
from functools import cache
from importlib import import_module
from importlib.util import find_spec
import inspect
from pathlib import Path
import re
import sys


PARAMETERS = ("root", "names", "read", "project", "tracked")
SUBJECT = re.compile(r"[A-Z][A-Za-z0-9]{1,30}")  # what a starter's example is about, as a type name
FORBIDDEN = {"builtins", "subprocess", "importlib", "ctypes", "socket", "http", "urllib", "shutil",
             "multiprocessing", "threading", "pty", "webbrowser"}
DYNAMIC = {"__import__", "__builtins__", "eval", "exec"}
MUTATION_METHODS = {"popen", "write_text", "write_bytes", "unlink", "mkdir", "rmdir", "touch", "chmod", "chown",
                    "symlink_to", "hardlink_to", "rmtree", "removedirs", "makedirs"}
DANGEROUS_OS_NAMES = {"system", "popen", "remove", "unlink", "rename", "replace", "rmdir", "removedirs", "mkdir",
                      "makedirs", "chmod", "chown", "symlink", "link"}


def _bound_in_node(node):
    """Names bound directly in one lexical scope body (without descending into nested scopes)."""
    bound = set()
    stack = list(ast.iter_child_nodes(node))
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        args = node.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
            bound.add(arg.arg)
        if args.vararg:
            bound.add(args.vararg.arg)
        if args.kwarg:
            bound.add(args.kwarg.arg)
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(current.name)
            continue
        if isinstance(current, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(current, ast.Name) and isinstance(current.ctx, ast.Store):
            bound.add(current.id)
        elif isinstance(current, ast.ExceptHandler) and current.name:
            bound.add(current.name)
        elif isinstance(current, ast.Assign):
            if any(isinstance(value, ast.Name) and value.id in {"open", "system", "compile"}
                   for value in ast.walk(current.value)):
                # Do not treat `open = open`, `system = system`, or `compile = compile` as shadowing the builtin.
                continue
        elif isinstance(current, (ast.AnnAssign, ast.NamedExpr)):
            if current.value is not None and any(
                    isinstance(value, ast.Name) and value.id in {"open", "system", "compile"}
                    for value in ast.walk(current.value)):
                continue
        stack.extend(ast.iter_child_nodes(current))
    return bound


def _check_scope_ops(path, scope_node, outer_bound, os_aliases):
    local_bound = outer_bound | _bound_in_node(scope_node)
    stack = list(ast.iter_child_nodes(scope_node))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                             ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            _check_scope_ops(path, node, local_bound, os_aliases)
            continue
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {"open", "system", "compile"}:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation {node.func.id}")
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"open", "system"}:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation {node.func.attr}")
        if isinstance(node, ast.Name):
            if node.id == "compile" and "compile" not in local_bound:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation compile")
            if node.id == "open" and "open" not in local_bound:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation open")
            if node.id == "system" and isinstance(node.ctx, ast.Load) and "system" not in local_bound:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation system")
        elif isinstance(node, ast.Attribute):
            if node.attr in MUTATION_METHODS:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation {node.attr}")
            if (node.attr in DANGEROUS_OS_NAMES and isinstance(node.value, ast.Name)
                    and node.value.id in os_aliases):
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation {node.attr}")
        stack.extend(ast.iter_child_nodes(node))


def _check_helper_cycles(deps):
    """Raise ValueError if private helper imports contain a cycle."""
    visiting, visited = [], set()

    def visit(name):
        if name in visiting:
            cycle = visiting[visiting.index(name):] + [name]
            raise ValueError("Circular technology helper import: " + " -> ".join(cycle))
        if name in visited:
            return
        visiting.append(name)
        for dep in sorted(deps.get(name, ())):
            if dep in deps:
                visit(dep)
        visiting.pop()
        visited.add(name)

    for helper in sorted(deps):
        visit(helper)


def _helper_imports(path, helpers):
    parsed = ast.parse(path.read_bytes(), filename=str(path))
    found = set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = ["." * node.level + (node.module or "")]
        else:
            continue
        for name in names:
            if name in helpers:
                found.add(name)
    return found


def check_source(path, helpers=None):
    """Check all imports and dangerous operations before loading the module."""
    if path.is_symlink() or not path.is_file() or not path.stem.isidentifier():
        raise ValueError(f"{path.name} must be a regular module in the technologies package")
    try:
        parsed = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError) as error:
        raise ValueError(f"Cannot read technology {path.name}: {error}") from error
    all_helpers = (helpers if helpers is not None else
                   {f"{__name__}.{p.stem}" for p in path.parent.glob("_*.py")
                    if p.name != "__init__.py" and not p.is_symlink()})
    if path.stem.startswith("_"):
        if any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "recognise"
               for item in parsed.body):
            raise ValueError(f"{path.name} defines recognise and needs a filename without a leading underscore")
        allowed_helpers = set(all_helpers) - {f"{__name__}.{path.stem}"}
    else:
        allowed_helpers = set(all_helpers)
    os_aliases = set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
            for alias in node.names:
                if alias.name == "os" or alias.name.startswith("os."):
                    os_aliases.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            names = ["." * node.level + (node.module or "")]
            if node.level == 0 and node.module == "os":
                for alias in node.names:
                    if alias.name in DANGEROUS_OS_NAMES or alias.name == "*":
                        raise ValueError(f"{path.name}:{node.lineno} forbidden import os.{alias.name}")
        else:
            names = []
        for name in names:
            top = name.split(".")[0]
            if name != "verrun.proposal_common" and name not in allowed_helpers and (
                    top in FORBIDDEN or top not in sys.stdlib_module_names):
                raise ValueError(f"{path.name}:{node.lineno} forbidden import {name}")
        if isinstance(node, ast.alias):
            name = node.name
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        else:
            continue
        if name in DYNAMIC:
            raise ValueError(f"{path.name}:{node.lineno} forbidden operation {name}")
    _check_scope_ops(path, parsed, set(), os_aliases)


def validate_function(module, name, parameters):
    function = getattr(module, name, None)
    message = f"{Path(module.__file__).name} must define {name}({', '.join(parameters)})"
    if (not inspect.isfunction(function) or function.__module__ != module.__name__
            or inspect.iscoroutinefunction(function) or inspect.isgeneratorfunction(function)
            or inspect.isasyncgenfunction(function)):
        raise ValueError(message)
    actual = inspect.signature(function).parameters
    if tuple(actual) != parameters or any(p.default is not inspect.Parameter.empty
                                         or p.kind != inspect.Parameter.POSITIONAL_OR_KEYWORD
                                         for p in actual.values()):
        raise ValueError(message)


def register(ordered, module, key):
    position = getattr(module, key, None)
    filename = Path(module.__file__).name
    if type(position) is not int:
        raise ValueError(f"{filename} must define an integer {key}")
    if position in ordered:
        previous = Path(ordered[position].__file__).name
        raise ValueError(f"{filename} and {previous} both declare {key} = {position}")
    ordered[position] = module


@cache
def discover():
    """Import only direct children of this package, ordered independently for proposals and starters."""
    proposals, starters = {}, {}
    folder = Path(__file__).parent
    if folder.is_symlink():
        raise ValueError("The technologies package must be a regular directory")
    # A proposal may load its family helper immediately. Check every path and import
    # before executing the first module so a symlink or shadow package cannot win.
    paths = {f"{__name__}.{p.stem}": p for p in sorted(folder.iterdir())
             if p.suffix == ".py" and p.name != "__init__.py"}
    helpers = {name for name, path in paths.items() if path.stem.startswith("_")}
    for qualified, path in paths.items():
        check_source(path, helpers)
        spec = find_spec(qualified)
        if spec is None or spec.origin != str(path) or spec.submodule_search_locations is not None:
            raise ValueError(f"{path.name} resolves outside its installed source file")
    _check_helper_cycles({name: _helper_imports(paths[name], helpers) for name in helpers})
    for qualified, path in paths.items():
        if qualified in helpers:
            continue
        try:
            module = import_module(qualified)
        except Exception as error:
            raise ValueError(f"Cannot load technology {path.name}: {error}") from error
        validate_function(module, "recognise", PARAMETERS)
        if getattr(module, "__all__", None) != ["recognise"]:
            raise ValueError(f"{path.name} must export only recognise in __all__")
        register(proposals, module, "ORDER")
        if any(hasattr(module, key) for key in ("starter", "STARTER", "STARTER_ORDER")):
            subject = getattr(module, "STARTER_SUBJECT", None)
            if subject is not None and not (isinstance(subject, str) and SUBJECT.fullmatch(subject)):
                raise ValueError(f"{path.name} must define STARTER_SUBJECT as one English word such as Order")
            questions = getattr(module, "STARTER_QUESTIONS", ())
            if questions and not (subject and isinstance(questions, tuple) and all(
                    isinstance(entry, tuple) and len(entry) == 2 and all(isinstance(v, str) and v for v in entry)
                    for entry in questions)):
                raise ValueError(f"{path.name} must define STARTER_QUESTIONS as pairs of a key and a yes or no question, "
                                 "beside STARTER_SUBJECT")
            validate_function(module, "starter", ("project", "about") + (("subject",) if subject else ())
                              + (("options",) if questions else ()))
            if not isinstance(getattr(module, "STARTER", None), str) or not module.STARTER.strip():
                raise ValueError(f"{path.name} must define the STARTER label")
            register(starters, module, "STARTER_ORDER")
    return (tuple(proposals[key].recognise for key in sorted(proposals)),
            tuple(starters[key] for key in sorted(starters)))


@cache
def script_languages():
    """Collect optional file suffix and language metadata from installed modules."""
    result = {}
    for recognise in discover()[0]:
        module = sys.modules[recognise.__module__]
        entries = getattr(module, "BUILD_SCRIPT_LANGUAGES", ())
        if not isinstance(entries, tuple):
            raise ValueError(f"{module.__name__} must define BUILD_SCRIPT_LANGUAGES as a tuple")
        for entry in entries:
            if (not isinstance(entry, tuple) or len(entry) != 2
                    or not all(isinstance(v, str) and v for v in entry)
                    or not entry[0].startswith(".") or entry[0] in result):
                raise ValueError(f"{module.__name__} has invalid or duplicate build script metadata")
            result[entry[0]] = entry[1]
    return tuple(sorted(result.items(), key=lambda entry: (-len(entry[0]), entry[0])))


def script_language(name):
    return next((language for suffix, language in script_languages() if name.endswith(suffix)), None)
