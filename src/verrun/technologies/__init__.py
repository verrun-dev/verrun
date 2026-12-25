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
FORBIDDEN = {"builtins", "subprocess", "importlib"}
DYNAMIC = {"__import__", "__builtins__", "eval", "exec"}
SIDE_EFFECTS = {"system", "popen", "write_text", "write_bytes", "unlink", "mkdir", "touch", "open"}


def check_source(path, helpers=None):
    """Check all imports before loading the module. This is a convention for reviewed engine code."""
    if path.is_symlink() or not path.is_file() or not path.stem.isidentifier():
        raise ValueError(f"{path.name} must be a regular module in the technologies package")
    try:
        parsed = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError) as error:
        raise ValueError(f"Cannot read technology {path.name}: {error}") from error
    if path.stem.startswith("_"):
        if any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "recognise"
               for item in parsed.body):
            raise ValueError(f"{path.name} defines recognise and needs a filename without a leading underscore")
        helpers = ()
    elif helpers is None:
        helpers = {f"{__name__}.{p.stem}" for p in path.parent.glob("_*.py")
                   if p.name != "__init__.py" and not p.is_symlink()}
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = ["." * node.level + (node.module or "")]
        else:
            names = []
        for name in names:
            top = name.split(".")[0]
            if name != "verrun.proposal_common" and name not in helpers and (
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
        if name in DYNAMIC or name in SIDE_EFFECTS:
            raise ValueError(f"{path.name}:{node.lineno} forbidden operation {name}")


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
