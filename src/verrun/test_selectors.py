"""Pure rules mapping reported test suites and failures to approved test files and selectors.

SELECTOR_KINDS is the one list of the [quality.red] selector kinds. A kind is its entry there and its matching in
selector_file, failure_in_file and selected_failure below. Technology modules name a kind as data and add none."""
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class SelectorKind:
    """What a task's red_suite is in a project of one kind, and how the models are told."""
    refine: str                  # what red_suite is, in the refine prompt; {hint} is [quality.red] suite, when set
    refine_update: str           # what red_suite is there when an approved line change is the RED proof
    suggest: str = ""            # the selector in the suggest prompt; empty: [quality.red] suite
    is_path: bool = False        # the selector is the repository path of the test file, else a dotted name
    declared_name: bool = False  # a test file that declares a package is named in full: its package and its stem


SUITE_NAME = ("the name the test report gives the suite of the new tests{hint}, never a file path, and the name of "
              "one test file without its extension is one of its dot-separated parts")
SELECTOR_KINDS = {
    "legacy": SelectorKind(SUITE_NAME, "the suite of its file", declared_name=True),
    "jvm_class": SelectorKind(SUITE_NAME, "the suite of its file", declared_name=True),
    "python_module": SelectorKind(
        "the Python test module name (one approved test file, dotted module or unique file stem)",
        "the suite of its file"),
    "file_path": SelectorKind(
        "the exact repository-relative path of one approved test file", "the exact path of its file",
        suggest="the repository-relative test file path", is_path=True),
}
DOTTED_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]+")


def selector_kind(red):
    """The kind of a [quality.red] table. A project that names none is legacy."""
    return SELECTOR_KINDS[red.get("selector_kind", "legacy")]


def refine_selectors(red):
    """What the refine prompt says red_suite is, and what it is when an approved line change is the RED proof."""
    kind = selector_kind(red)
    hint = f" ({red['suite']})" if "suite" in red else ""
    return kind.refine.replace("{hint}", hint), kind.refine_update


def suggest_selector(red):
    """What the suggest prompt says the RED selector is."""
    return selector_kind(red).suggest or red.get("suite", "the configured RED suite name")


def valid_selector(selector, test_files, kind):
    """Whether a refiner's red_suite has the form of the kind: the path of an approved test file, or a dotted name."""
    if not isinstance(selector, str):
        return False
    return selector in test_files if SELECTOR_KINDS[kind].is_path else bool(DOTTED_NAME.fullmatch(selector))


def source_module(path):
    """Resolve a conventional JVM source path when a diagnostic has no project settings."""
    match = re.match(r"(.+?)/src/[^/]+/(?:java|kotlin)/", path)
    return match[1] if match and path.endswith((".java", ".kt")) else None


def belongs(suite, path, module=None):
    """Whether a reported suite belongs to an approved test file. The one rule for it, for every build tool.

    The last part of the suite's dotted name, without what follows the first $, is the file's name without its
    extension: DslTest.kt holds com.example.shop.dsl.DslTest and its nested DslTest$Inner, test_calc.py holds
    tests.test_calc, and demo.kt does not hold no.verrun.demo.OrderTest. When the module of the report is known
    and not empty, the file must also lie in that module's folder: shop/src/test/kotlin/a/CalcTest.kt lies in
    shop, and not in billing or in sho. Unknown or empty, as for a failure saved by an earlier version and for a
    report at the root of the repository, the name alone decides."""
    name = str(suite or "").split("$", 1)[0].rsplit(".", 1)[-1]
    if not name or name != Path(path).stem:
        return False
    if not module:
        return True
    if owner := source_module(path):
        return owner == module.rstrip("/")
    return path.startswith(module.rstrip("/") + "/")


def selector_file(selector, path, kind="legacy"):
    if kind == "file_path":
        return selector == path
    if kind == "python_module":
        module = str(Path(path).with_suffix("")).replace("/", ".")
        return selector in {module, Path(path).stem}
    return belongs(selector, path)


# These report readers normalise the owner to the source path, relative to the module.
PATH_IDENTITIES = frozenset({"classname_path", "binary_name"})


def reports_path(identity, path):
    """A nextest binary maps to a direct integration target. Nested helpers have no binary."""
    if identity == "binary_name":
        return bool(re.fullmatch(r"(?:.+/)?tests/[\w-]+\.rs", path))
    return identity == "classname_path"


def method_in_scope(task, method):
    """Only the JVM class selector guarantees the inventory owner names a class in a matching file.

    Other report formats may identify a binary or package. Their inventories can prove a new
    method ran, but cannot generally bind that method to a file.
    """
    return (task.get("red_selector_kind") != "jvm_class"
            or any(belongs(method.owner, path, method.module) for path in task["test_files"]))


def failure_in_file(failure, path, kind):
    module = failure.get("module")
    if kind in {"legacy", "jvm_class"}:
        return belongs(failure.get("class") or failure.get("suite"), path, module)
    if module and not path.startswith(module + "/"):
        return False
    relative = path[len(module) + 1:] if module else path
    if origin := failure.get("origin"):
        return origin.partition("::")[0] == relative
    dotted = str(Path(relative).with_suffix("")).replace("/", ".")
    owner = failure.get("class") or failure.get("suite") or ""
    return owner == dotted or owner.startswith(dotted + ".") or (
        kind == "python_module" and owner == Path(path).stem)


def own_test(task, failure):
    """Reported test ownership is independent from the command's RED selector."""
    kind = task.get("red_selector_kind", "legacy")
    return any(failure_in_file(failure, path, kind) for path in task.get("test_files") or [])


def selected_failure(task, failure, kind):
    if kind == "legacy":
        if failure["suite"] != task["red_suite"]:
            return False
        if task.get("test_files") is None and not failure.get("module"):
            return True
    paths = [path for path in task.get("test_files") or () if selector_file(task["red_suite"], path, kind)]
    if len(paths) != 1 or not failure_in_file(failure, paths[0], kind):
        return False
    if kind == "jvm_class":
        owner = failure.get("class") or failure["suite"]
        return owner == task["red_suite"] or owner.startswith(task["red_suite"] + "$")
    return True


def outside(task, failures):
    """The failed tests in a suite the task does not write: its change cannot be what they test."""
    return [item for item in failures if not own_test(task, item)]


def reported_targets(targets, methods):
    """Only one file may claim a reported method. Subtests belong to the top-level Go function."""
    paths = {}
    for path, names in targets.items():
        for name in names:
            paths[name] = path if name not in paths else None
    return {path for method in methods
            for key in ((method.owner, method.method.partition("/")[0]), (method.owner, None))
            if (path := paths.get(key))}


def approved_failures(task, failures, rule):
    """A package-wide run can also catch marked failures in approved companion files."""
    kind = rule.get("selector_kind", "legacy")
    if rule.get("report_format") == "go_json":
        from .evidence.go_json import whole_module
        if whole_module(rule):
            scope = {**task, "red_selector_kind": kind}
            return (any(selected_failure(task, f, kind) for f in failures)
                    and all(own_test(scope, f) for f in failures))
    return all(selected_failure(task, f, kind) for f in failures)
