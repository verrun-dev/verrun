"""Bind new JVM unit and integration tests to full-build reports.

verification.python_methods does the same for Python tests. The workflow reaches its functions here, and this
import is what makes that module part of every approval (rules.guarded_sources).
"""
from pathlib import PurePosixPath
import re

from .class_evidence import PossibleReport, RequiredClass, class_test_scope
from .core import require, safe_path, sha
from . import module_red
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .intake import declared_suite_name
from .quality import approved_text, module_of, required
from .test_selectors import selector_file, selector_kind
from .verification.python_methods import (PYTHON_PROOF, check_python_methods, new_python_tests, record_python_proof,
                                          verify_python_proof)  # noqa: F401 (re-exported)
from .verification_coverage import INTEGRATION_PATTERN


JVM_SOURCE = re.compile(r"(?:(.+)/)?src/([^/]+)/(?:java|kotlin)/.*\.(?:java|kt)")
UNIT = re.compile(r"(?:(.+)/)?src/test/(?:java|kotlin)/(?:.*/)?([^/]+)\.(?:java|kt)")
INTEGRATION_PATH = re.compile(r"(?:(.+)/)?src/(?:it|integrationTest)/(?:java|kotlin)/(?:.*/)?([^/]+)\.(?:java|kt)")
UNIT_STEM = re.compile(r"Test.+|.+Tests?|.+TestCase|.+Specs?")


def is_integration_path(path):
    """Use the same source roots and IT naming rules as RED and coverage discovery."""
    return bool((INTEGRATION_PATH.fullmatch(path) or UNIT.fullmatch(path)) and module_red.integration_test(path))


def test_owner(path, text):
    """Look for concrete test classes. Do not assign a report to a helper or abstract base."""
    from .technologies._jvm_methods import NON_CODE, TEST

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


def added_test_sources(root, manifest, edits):
    """Keep the approved text of existing JVM files that gained test annotations."""
    def annotations(source):
        from .technologies._jvm_methods import NON_CODE, TEST

        return len(TEST.findall(NON_CODE.sub(" ", source)))

    result = {}
    for path, text in edits.items():
        if not path.endswith((".java", ".kt")) or manifest.get(path, {}).get("kind") not in {"F", "X"}:
            continue
        source = safe_path(root, path)
        if source.is_file():
            original = approved_text(root, manifest[path], path)
            if annotations(text) > annotations(original):
                result[path] = original
    return result


def unit_owner(path, text):
    if is_integration_path(path):
        return None
    return test_owner(path, text)


def integration_owners(path, text, before=""):
    """A Kotlin integration source may collect several top-level classes in one file."""
    if not is_integration_path(path):
        return ()
    return _jvm_owners(path, text, before)


def companion_classes(options, task, manifest, edits):
    classes = module_red.companions(options, task)
    for item in classes:
        text = edits.get(item.path)
        require(text and sha(text.encode()) != manifest.get(item.path, {}).get("sha256")
                and test_owner(item.path, text) == item.owner,
                f"MISSING_EVIDENCE: expected an edited integration test {item.path} declaring {item.owner}")
    return classes


def _jvm_reports(options, task, records):
    """Index eligible groups by module once, omitting unavailable optional runtimes."""
    missing = {r["gate"] for r in records if r.get("passed") and r.get("missing")}
    reports = {}
    for check in options["checks"]:
        if (not required(check, task) or check.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT
                or ("java" in check and check["name"] in missing and not options["require_all_java_versions"])):
            continue
        for label, pattern in check.get("reports", {}).items():
            module = module_of(pattern, options["build_directories"])
            reports.setdefault(module, {})[report_key(check["name"], label)] = pattern
    return reports


def _annotated_classes(source):
    """Count test annotations by top-level class even when report labels obscure method names."""
    from .technologies._jvm_methods import ANNOTATION, CLASS, NON_CODE, TEST

    code = ANNOTATION.sub(r"\1 ", NON_CODE.sub(" ", source))
    counts = {}
    depth = start = 0
    for brace in re.finditer(r"[{}]", code):
        if brace[0] == "{":
            if not depth:
                header = code[start:brace.start()]
                names = CLASS.findall(header)
                start = brace.end()
            depth += 1
        elif depth:
            depth -= 1
            if depth:
                continue
            body = code[start:brace.start()]
            start = brace.end()
            if names and not re.search(r"\babstract\b", header):
                owner = declared_suite_name(names[-1], code) or names[-1]
                counts[owner] = len(TEST.findall(body))
    return counts


def _jvm_owners(path, text, before):
    """A source may contain several concrete test classes and unrelated fixtures."""
    from .technologies._jvm_methods import integration_test_owners

    owners = integration_test_owners(text, declared_suite_name, before=before)
    if owners:
        return owners
    owner = test_owner(path, text) if is_integration_path(path) else unit_owner(path, text)
    if not owner:
        return ()
    # A matching filename must not let an unreported sibling disappear. Only
    # the class is inferred here. Method evidence still uses the original source.
    prior = _annotated_classes(before)
    changed = sorted(name for name, count in _annotated_classes(text).items() if count > prior.get(name, 0))
    return changed or (owner,)


def _supplementary_red(task):
    return (task.get("verification") == "red" and task.get("red_suite")
            and len(task.get("test_files") or ()) > 1)


def with_unit_reports(options, task, manifest, edits, explicit, records, additions=()):
    """Preserve exact mappings. Only a class without a naming convention may use alternative groups."""
    red = options.get("red", {})
    pattern = red.get("reports")
    if (not (class_test_scope(task) or _supplementary_red(task)) or not pattern
            or not selector_kind(red).declared_name or red.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT
            or red.get("report_identity", "default") != "default" or "{" in pattern.replace("{module}", "")):
        return explicit

    reports = _jvm_reports(options, task, records)
    integration_patterns = set(options.get("integration_reports", ()))
    result = explicit.copy()
    files = {(item.module, item.owner): item.path for item in explicit}
    for path in task.get("test_files") or ():
        if _supplementary_red(task) and selector_file(task["red_suite"], path, "jvm_class"):
            continue  # RED already proves its selected class.
        match = JVM_SOURCE.fullmatch(path)
        if not match or (path not in additions and manifest.get(path, {}).get("kind", "M") != "M"):
            continue
        module, source_set = match[1] or "", match[2]
        before = additions.get(path, "") if isinstance(additions, dict) else ""
        owners = _jvm_owners(path, edits.get(path) or "", before)
        mapped = {item for item in explicit if item.path == path}
        owners = set(owners) - {item.owner for item in mapped}
        if not owners:
            continue
        available = reports.get(module, {})
        requirement = RequiredClass
        if mapped:
            groups = {item.group for item in mapped}
        elif is_integration_path(path):
            groups = {group for group, value in available.items()
                      if value in integration_patterns or INTEGRATION_PATTERN.search(value)}
            # Other test tasks in the same module must not run this class too.
            if source_set == "integrationTest":
                groups = {g for g in groups if "/test-results/integrationTest/" in available[g]} or groups
            if not groups:
                continue  # require_mapped_jvm_tests reports missing integration configuration.
        elif source_set == "test" and UNIT_STEM.fullmatch(PurePosixPath(path).stem):
            groups = {group for group, value in available.items() if value == pattern.replace("{module}", module)}
            require(groups, f"CONFIGURATION_REQUIRED: No matching unit report for {path}. "
                    "Check [[quality.checks]] and [[quality.test_classes]].")
        else:
            requirement = PossibleReport
            groups = {group for group, value in available.items()
                      if source_set == "test" or f"/test-results/{source_set}/" in value}
            require(groups, f"MISSING_EVIDENCE: no matching report group for {path}. "
                    "Check test discovery and the module's report groups.")
        for owner in sorted(owners):
            other = files.setdefault((module, owner), path)
            require(other == path, f"Ambiguous test class {owner} in {other} and {path}")
            result.update(requirement(path, group, module, owner) for group in groups)
    return result


def require_mapped_jvm_tests(options, task, manifest, edits, additions, classes):
    """Fail clearly when a new/expanded JVM integration test class has no mapped report group."""
    red = options.get("red", {})
    if (not (class_test_scope(task) or _supplementary_red(task)) or not selector_kind(red).declared_name
            or red.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT
            or red.get("report_identity", "default") != "default"):
        return
    covered = {item.path for item in classes}
    for path in task.get("test_files") or ():
        if path in covered or (path not in additions and manifest.get(path, {}).get("kind", "M") != "M"):
            continue
        if _supplementary_red(task) and selector_file(task["red_suite"], path, "jvm_class"):
            continue
        if integration_owners(path, edits.get(path) or ""):
            require(False,
                    f"CONFIGURATION_REQUIRED: No matching integration report for {path}. "
                    "Configure failsafe/integrationTest reports in [[quality.checks]] "
                    "or map the class in [[quality.test_classes]].")
