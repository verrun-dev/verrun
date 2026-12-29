"""Bind new unit and integration tests to full-build reports."""
import json
from pathlib import PurePosixPath
import re

from .class_evidence import PossibleReport, RequiredClass, class_test_scope
from .core import atomic_write, json_sha, require, safe_path, sha
from . import module_red
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .intake import declared_suite_name
from .quality import approved_text, module_of, python_report_modules, required
from .rules import python_scopes
from .test_selectors import selector_file, selector_kind
from .verification_coverage import INTEGRATION_PATTERN


PYTHON_PROOF = "baseline-inventory/python-methods.json"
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


def new_python_tests(manifest, edits):
    """Standard discovery names only. Existing files, helpers and approved replacements retain their own checks."""
    return {path: text for path, text in edits.items()
            if path.endswith(".py") and manifest.get(path, {}).get("kind", "M") == "M"
            and (PurePosixPath(path).name.startswith("test") or path.endswith("_test.py"))}


def _read_python_source(root, path, manifest=None, edits=None):
    if edits is not None and path in edits:
        return edits[path]
    if manifest is not None and manifest.get(path, {}).get("kind", "M") == "M":
        return None
    if root is None:
        return None
    try:
        target = safe_path(root, path)
        return target.read_text(encoding="utf-8") if target.is_file() else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _extract_python_proof(baseline, candidate):
    """Normalize baseline/candidate Python inventories to SHA-256 hashes only (no raw method names)."""
    def origins(groups):
        return {("/".join(filter(None, (method.module, method.owner))), method.method)
                for group in groups.values() for method, count in group.items()
                if count > 0 and method.owner.endswith(".py")}

    def dotted(groups):
        # Reports written in a module use names relative to that module's root.
        return {(".".join(filter(None, (method.module.replace("/", "."), method.owner))), method.method)
                for group in groups.values() for method, count in group.items()
                if count > 0 and not method.owner.endswith(".py")}

    old_o, cur_o = origins(baseline), origins(candidate)
    add_o = cur_o - old_o
    old_d, cur_d = dotted(baseline), dotted(candidate)
    add_d = cur_d - old_d
    owners = {(path, name.rpartition(".")[0]) for path, name in old_o | cur_o}
    return {
        "version": 1,
        "native": any("." in name for _, name in cur_o),
        "has_origins": bool(cur_o),
        "owner_hashes": sorted(json_sha(["py-owner", p, o]) for p, o in owners),
        "added_origin_hashes": sorted(json_sha(["py-method", p, m]) for p, m in add_o),
        "added_origin_path_hashes": sorted(json_sha(["py-path", p]) for p, _ in add_o),
        "current_origin_hashes": sorted(json_sha(["py-method", p, m]) for p, m in cur_o),
        "added_dotted_owner_hashes": sorted(json_sha(["py-dotted-owner", o]) for o in {o for o, _ in add_d}),
        "added_dotted_method_hashes": sorted(json_sha(["py-dotted-method", o, m]) for o, m in add_d),
        "has_dotted_owners": any("." in o for o, _ in old_d | cur_d),
        "added_bare_method_hashes": sorted(json_sha(["py-bare-method", m]) for _, m in add_d),
    }


def record_python_proof(evidence, proof):
    """Save hashed Python discovery evidence alongside the GREEN checkpoint."""
    atomic_write(safe_path(evidence, PYTHON_PROOF), json.dumps(proof, sort_keys=True).encode())


def _check_python_with_proof(root, manifest, edits, proof, updates=()):
    def declarations(text):
        return {(owner, name) for owner, scope in (python_scopes(text) or {}).items()
                for name, (direct, _) in scope["defined"].items() if direct and name.startswith("test")}

    paths = {path for path in edits if path.endswith(".py")}
    paths.update(item["path"] for item in updates if item["path"].endswith(".py"))
    if not paths:
        return
    from .technologies._python_discovery import collected_methods, direct_cases

    has_origins = bool(proof.get("has_origins"))
    native = bool(proof.get("native"))
    owner_hashes = set(proof.get("owner_hashes") or ())
    added_hashes = set(proof.get("added_origin_hashes") or ())
    added_path_hashes = set(proof.get("added_origin_path_hashes") or ())
    current_hashes = set(proof.get("current_origin_hashes") or ())
    added_dotted_owners = set(proof.get("added_dotted_owner_hashes") or ())
    added_dotted_methods = set(proof.get("added_dotted_method_hashes") or ())
    has_dotted_owners = bool(proof.get("has_dotted_owners"))
    added_bare_methods = set(proof.get("added_bare_method_hashes") or ())
    seen_methods = {}

    def read_source(path):
        return _read_python_source(root, path, manifest, edits)

    # Even an owner without dots can identify a flat Python module. In that case
    # never let the same bare method name stand in for another file's report.
    named_modules = any(json_sha(["py-dotted-owner", module]) in added_dotted_owners
                        for path in paths for module in python_report_modules(path))

    for path in sorted(paths):
        new_file = manifest.get(path, {}).get("kind", "M") == "M"
        before = "" if new_file else safe_path(root, path).read_text()
        if path in edits:
            text = edits[path]
            new_decls = sorted(declarations(text) - declarations(before))
            if new_decls:
                def known(owner):
                    return json_sha(["py-owner", path, owner]) in owner_hashes

                methods = collected_methods(path, text, new_decls, read_source, known, native, new_file)
                required_methods = sorted(set(methods))
                if has_origins:
                    for owner, name in required_methods:
                        if known(owner) or not owner or native:
                            method = ".".join(filter(None, (owner, name)))
                            require(json_sha(["py-method", path, method]) in added_hashes,
                                    f"MISSING_EVIDENCE: GREEN did not confirm a new test method in {path}: {method}")
                    # Prevent sibling-file masking when a new test file declares tests under a base or test class.
                    require(not required_methods or json_sha(["py-path", path]) in added_path_hashes,
                            f"MISSING_EVIDENCE: GREEN did not confirm any executed new test in {path}. "
                            "Check test discovery, base classes and runner patterns.")
                else:
                    modules = python_report_modules(path)
                    for owner, name in required_methods:
                        method = ".".join(filter(None, (owner, name)))
                        if has_dotted_owners or named_modules:
                            # Some reporters give only the module. Once the class is identified,
                            # a module function with the same name cannot stand in for its method.
                            classes = {f"{module}.{owner}" for module in modules if owner}
                            owners = {o for o in classes if json_sha(["py-dotted-owner", o]) in added_dotted_owners}
                            matches = {json_sha(["py-dotted-method", o, name])
                                       for o in owners or modules} & added_dotted_methods
                        else:
                            matches = {json_sha(["py-bare-method", name])} & added_bare_methods
                        require(matches,
                                f"MISSING_EVIDENCE: GREEN did not confirm a new test method in {path}: {method}")
                        for key in matches:
                            prior = seen_methods.setdefault(key, (path, method))
                            require(prior == (path, method),
                                    f"MISSING_EVIDENCE: GREEN report cannot distinguish {prior[0]}:{prior[1]} "
                                    f"from {path}:{method}")
        changed = [item for item in updates if item["path"] == path]
        if not native or not changed:
            continue
        existing = direct_cases(before)
        for item in changed:
            # Approved anchors are unique whole lines in the original. Only bind replacements
            # entirely inside one direct test body, leaving fixtures and shared helpers alone.
            anchor = item["before"].removesuffix("\n")
            source = "\n" + before + "\n"
            start = source.find("\n" + anchor + "\n")
            if start < 0:
                continue
            first = source.count("\n", 0, start + 1)
            last = first + anchor.count("\n")
            for owner, methods in existing.items():
                for method in methods:
                    if method.lineno < first and last <= method.end_lineno:
                        name = f"{owner}.{method.name}"
                        require(json_sha(["py-method", path, name]) in current_hashes,
                                f"MISSING_EVIDENCE: GREEN did not run the updated test in {path}: {name}")


def check_python_methods(root, manifest, edits, baseline, candidate, updates=(), *, evidence=None):
    """Bind direct, indirect and standalone Python test additions and replacements to exact origins."""
    proof = _extract_python_proof(baseline, candidate)
    _check_python_with_proof(root, manifest, edits, proof, updates=updates)
    if evidence is not None:
        record_python_proof(evidence, proof)


def verify_python_proof(evidence, root, manifest, edits, updates=()):
    """Re-verify saved Python method proof using the exact same rules as a fresh GREEN build."""
    paths = {path for path in edits if path.endswith(".py")}
    paths.update(item["path"] for item in updates if item["path"].endswith(".py"))
    if not paths:
        return
    path = safe_path(evidence, PYTHON_PROOF)
    try:
        proof = json.loads(path.read_bytes()) if path.is_file() else None
    except (OSError, ValueError, RecursionError):
        proof = None
    require(isinstance(proof, dict) and proof.get("version") == 1,
            "MISSING_EVIDENCE: saved GREEN checkpoint lacks Python per-file test proof. Rerun GREEN.")
    _check_python_with_proof(root, manifest, edits, proof, updates=updates)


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
