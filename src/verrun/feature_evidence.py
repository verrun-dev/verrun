"""Bind conventional new unit tests to full-build reports when the project has no matching rule."""
from pathlib import PurePosixPath
import re

from .class_evidence import RequiredClass, green_test_scope
from .core import require, safe_path, sha
from . import module_red
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .intake import declared_suite_name
from .quality import module_of, required
from .rules import python_scopes
from .test_selectors import selector_kind


UNIT = re.compile(r"(?:(.+)/)?src/test/(?:java|kotlin)/(?:.*/)?[^/]*Tests?\.(?:java|kt)")
TEST = re.compile(r"@(?:\w+\.)*(?:Test|RepeatedTest|ParameterizedTest)\b")
NON_CODE = re.compile(r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:[^"\\\n]|\\.)*"', re.S)


def test_owner(path, text):
    """Look for concrete test classes. Do not assign a report to a helper or abstract base."""
    stem = PurePosixPath(path).stem
    code = NON_CODE.sub(" ", text)
    if not TEST.search(code):
        return None
    declarations = re.findall(r"\b(abstract\s+)?class\s+(\w+)", code)
    if not declarations or any(abstract and name == stem for abstract, name in declarations):
        return None
    require(any(name == stem for _, name in declarations),
            f"MISSING_EVIDENCE: {path} has no matching class declaration for {stem}. "
            "Check the file name and the declared test class.")
    return declared_suite_name(stem, code) or stem


def added_test_classes(root, manifest, edits):
    """Only additional annotations in existing test sources can trigger a new class obligation."""
    def annotations(source):
        return len(TEST.findall(NON_CODE.sub(" ", source)))

    result = set()
    for path, text in edits.items():
        if not path.endswith((".java", ".kt")) or manifest.get(path, {}).get("kind") not in {"F", "X"}:
            continue
        source = safe_path(root, path)
        if source.is_file() and annotations(text) > annotations(source.read_text()):
            result.add(path)
    return result


def check_python_methods(root, manifest, edits, baseline, candidate):
    """For classes identified by exact source origins, check each direct new test definition."""
    def origins(groups):
        return {("/".join(filter(None, (method.module, method.owner))), method.method)
                for group in groups.values() for method, count in group.items()
                if count > 0 and method.owner.endswith(".py")}

    def declarations(text):
        return {(owner, name) for owner, scope in (python_scopes(text) or {}).items()
                for name, (direct, _) in scope["defined"].items() if direct and name.startswith("test")}

    if not any(path.endswith(".py") for path in edits):
        return
    old, current = origins(baseline), origins(candidate)
    # Never infer a class from the filename. Helpers and mixins can be inherited in other modules.
    owners = {(path, name.rpartition(".")[0]) for path, name in old | current}
    added = current - old
    for path, text in edits.items():
        if not path.endswith(".py") or not any(file == path for file, _ in owners):
            continue
        before = "" if manifest.get(path, {}).get("kind", "M") == "M" else safe_path(root, path).read_text()
        for owner, name in sorted(declarations(text) - declarations(before)):
            if (path, owner) in owners:
                method = ".".join(filter(None, (owner, name)))
                require((path, method) in added,
                        f"MISSING_EVIDENCE: GREEN did not confirm a new test method in {path}: {method}")


def unit_owner(path, text):
    return None if PurePosixPath(path).stem.startswith("IT") else test_owner(path, text)


def companion_classes(options, task, manifest, edits):
    classes = module_red.companions(options, task)
    for item in classes:
        text = edits.get(item.path)
        require(text and sha(text.encode()) != manifest.get(item.path, {}).get("sha256")
                and test_owner(item.path, text) == item.owner,
                f"MISSING_EVIDENCE: expected an edited integration test {item.path} declaring {item.owner}")
    return classes


def with_unit_reports(options, task, manifest, edits, explicit, records, additions=()):
    """Explicit matches win. Infer only the report shared by the test selector and full build."""
    red = options.get("red", {})
    pattern = red.get("reports")
    if (not green_test_scope(task) or not pattern
            or not selector_kind(red).declared_name or red.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT
            or red.get("report_identity", "default") != "default" or "{" in pattern.replace("{module}", "")):
        return explicit

    missing = {r["gate"] for r in records if r.get("passed") and r.get("missing")}
    checks = [check for check in options["checks"] if required(check, task)
              and check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
              and not ("java" in check and check["name"] in missing and not options["require_all_java_versions"])]
    result = explicit.copy()
    covered = {item.path for item in explicit}
    files = {(item.module, item.owner): item.path for item in explicit}
    for path in task.get("test_files") or ():
        if path in covered or (path not in additions and manifest.get(path, {}).get("kind", "M") != "M"):
            continue
        match = UNIT.fullmatch(path)
        if not match or not (owner := unit_owner(path, edits.get(path) or "")):
            continue
        module = match[1] or ""
        report = pattern.replace("{module}", module)
        groups = {report_key(check["name"], label) for check in checks
                  for label, value in check.get("reports", {}).items() if value == report}
        require(groups and module_of(report, options["build_directories"]) == module,
                f"CONFIGURATION_REQUIRED: No matching unit report for {path}. "
                "Check [[quality.checks]] and [[quality.test_classes]].")
        other = files.setdefault((module, owner), path)
        require(other == path, f"Ambiguous test class {owner} in {other} and {path}")
        result.update(RequiredClass(path, group, module, owner) for group in groups)
    return result
