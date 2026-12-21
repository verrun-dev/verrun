"""Pure rules mapping reported test suites and failures to approved test files and selectors."""
from pathlib import Path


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
    return not module or path.startswith(module.rstrip("/") + "/")


def selector_file(selector, path, kind="legacy"):
    if kind == "file_path":
        return selector == path
    if kind == "python_module":
        module = str(Path(path).with_suffix("")).replace("/", ".")
        return selector in {module, Path(path).stem}
    return belongs(selector, path)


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
