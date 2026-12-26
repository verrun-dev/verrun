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
DANGEROUS_OS_NAMES = {"open", "system", "popen", "remove", "unlink", "rename", "replace", "rmdir", "removedirs",
                      "mkdir", "makedirs", "chmod", "chown", "symlink", "link"}
DATA_NAMES = {"open", "system"}


def _binds(node, name):
    if isinstance(node, ast.Name):
        return node.id == name and not isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.alias):
        return (node.asname or node.name.split(".")[0]) == name
    if isinstance(node, ast.arg):
        return node.arg == name
    if isinstance(node, ast.MatchMapping):
        return node.rest == name
    return getattr(node, "name", None) == name


def _namespace_constructor(func, parents):
    """Only a uniquely imported types.SimpleNamespace establishes data attributes."""
    if not isinstance(func, ast.Name):
        return False
    bindings = [node for node in parents if _binds(node, func.id)]
    if len(bindings) != 1 or not isinstance(bindings[0], ast.alias) or bindings[0].name != "SimpleNamespace":
        return False
    source = parents[bindings[0]]
    return isinstance(source, ast.ImportFrom) and source.module == "types" and not source.level


def _binding(node, name, parents):
    """Prove a simple, earlier binding in this block. Never infer one from another branch or scope."""
    while node in parents:
        owner = parents[node]
        if isinstance(node, ast.stmt):
            for _, suite in ast.iter_fields(owner):
                if not isinstance(suite, list) or node not in suite:
                    continue
                for previous in reversed(suite[:suite.index(node)]):
                    if (isinstance(previous, ast.Assign) and len(previous.targets) == 1
                            and isinstance(previous.targets[0], ast.Name) and previous.targets[0].id == name):
                        return previous.value
                    if any(_binds(child, name) for child in ast.walk(previous)):
                        return None
        if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node in owner.body:  # Defaults, annotations and decorators run outside the function.
                args = owner.args
                return next((arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)
                             if arg.arg == name), None)
            return None
        if isinstance(owner, (ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return None
        node = owner
    return None


def _ordinary_data(node, parents):
    """Permit flags, parameters and declared data fields. Reject calls and references to unknown methods."""
    parent = parents[node]
    if isinstance(parent, ast.Call) and parent.func is node:
        return False
    if isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Store):
            return isinstance(parent, ast.Assign) and isinstance(parent.value, ast.Constant)
        return isinstance(node.ctx, ast.Load) and isinstance(_binding(node, node.id, parents), (ast.Constant, ast.arg))
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name):
        value = _binding(node, node.value.id, parents)
        return (isinstance(value, ast.Call) and _namespace_constructor(value.func, parents)
                and any(field.arg == node.attr for field in value.keywords))
    return False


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


def check_source(path, helpers=None):
    """Check reviewed engine code before import and return its private helper dependencies."""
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
    dependencies = set()
    parents = {child: parent for parent in ast.walk(parsed) for child in ast.iter_child_nodes(parent)}
    os_aliases = {alias.asname or "os" for node in ast.walk(parsed) if isinstance(node, ast.Import)
                  for alias in node.names if alias.name == "os" or alias.name.startswith("os.")}
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = ["." * node.level + (node.module or "")]
            if node.level == 0 and node.module == "os":
                for alias in node.names:
                    if alias.name in DANGEROUS_OS_NAMES or alias.name == "*":
                        raise ValueError(f"{path.name}:{node.lineno} forbidden import os.{alias.name}")
        else:
            names = []
        for name in names:
            if name in allowed_helpers:
                dependencies.add(name)
            top = name.split(".")[0]
            if name != "verrun.proposal_common" and name not in allowed_helpers and (
                    top in FORBIDDEN or top not in sys.stdlib_module_names):
                raise ValueError(f"{path.name}:{node.lineno} forbidden import {name}")
        if isinstance(node, ast.alias):
            name = node.name
            if name == "*" or node.asname in DATA_NAMES:
                raise ValueError(f"{path.name}:{node.lineno} forbidden import {name}")
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
            if name in DANGEROUS_OS_NAMES and isinstance(node.value, ast.Name) and node.value.id in os_aliases:
                raise ValueError(f"{path.name}:{node.lineno} forbidden operation {name}")
        else:
            continue
        if (name in DYNAMIC or name in MUTATION_METHODS
                or (name == "compile" and not isinstance(node, ast.Attribute))
                or (name in DATA_NAMES and not _ordinary_data(node, parents))):
            raise ValueError(f"{path.name}:{node.lineno} forbidden operation {name}")
    return dependencies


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
    dependencies = {}
    for qualified, path in paths.items():
        imports = check_source(path, helpers)
        if qualified in helpers:
            dependencies[qualified] = imports
        spec = find_spec(qualified)
        if spec is None or spec.origin != str(path) or spec.submodule_search_locations is not None:
            raise ValueError(f"{path.name} resolves outside its installed source file")
    _check_helper_cycles(dependencies)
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
