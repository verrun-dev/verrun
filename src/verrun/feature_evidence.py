"""Bind conventional new unit and integration tests to full-build reports."""
import ast
import json
from pathlib import PurePosixPath
import re

from .class_evidence import RequiredClass, green_test_scope
from .core import atomic_write, json_sha, require, safe_path, sha
from . import module_red
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key
from .intake import declared_suite_name
from .quality import module_of, python_report_modules, required
from .rules import python_scopes
from .test_selectors import selector_kind
from .verification_coverage import INTEGRATION_PATTERN


PYTHON_PROOF = "baseline-inventory/python-methods.json"
UNITTEST_BASES = {"TestCase", "IsolatedAsyncioTestCase"}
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


def added_test_classes(root, manifest, edits):
    """Only additional annotations in existing test sources can trigger a new class obligation."""
    def annotations(source):
        from .technologies._jvm_methods import NON_CODE, TEST

        return len(TEST.findall(NON_CODE.sub(" ", source)))

    result = set()
    for path, text in edits.items():
        if not path.endswith((".java", ".kt")) or manifest.get(path, {}).get("kind") not in {"F", "X"}:
            continue
        source = safe_path(root, path)
        if source.is_file() and annotations(text) > annotations(source.read_text()):
            result.add(path)
    return result


def direct_cases(text):
    """Recognize module-level unittest.TestCase subclasses without importing project code."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}
    modules, bases, cases = set(), set(), {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules.update(item.asname or item.name for item in node.names if item.name == "unittest")
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module == "unittest":
            bases.update(item.asname or item.name for item in node.names if item.name in UNITTEST_BASES)
        elif isinstance(node, ast.ClassDef) and any(
                (isinstance(base, ast.Name) and base.id in bases)
                or (isinstance(base, ast.Attribute) and base.attr in UNITTEST_BASES
                    and isinstance(base.value, ast.Name) and base.value.id in modules)
                for base in node.bases):
            cases[node.name] = [item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                                and item.name.startswith("test")]
    return cases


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


def _resolve_import_paths(current_path, module, level):
    """Candidate repository-relative .py paths for a Python ImportFrom without importing code."""
    parts = PurePosixPath(current_path).parts
    base_parts = ()
    if level:
        if level > len(parts):
            return ()
        base_parts = parts[:-level]
        target_parts = (*base_parts, *(module.split(".") if module else ()))
        candidates = []
        if target_parts:
            candidates.append("/".join(target_parts) + ".py")
            candidates.append("/".join((*target_parts, "__init__.py")))
        return tuple(candidates)
    if not module:
        return ()
    mod_parts = tuple(module.split("."))
    prefixes = [(), ("src",), ("tests",)]
    if len(parts) > 1:
        prefixes.append(parts[:-1])
    seen, out = set(), []
    for prefix in prefixes:
        for rel in ("/".join((*prefix, *mod_parts)) + ".py", "/".join((*prefix, *mod_parts, "__init__.py"))):
            if rel not in seen:
                seen.add(rel)
                out.append(rel)
    return tuple(out)


def _python_testcase_classes(path, text, *, root=None, manifest=None, edits=None, _seen=None, _depth=0):
    """Collect module-level direct and indirect unittest.TestCase subclasses without executing project code."""
    if _depth > 8 or not isinstance(text, str):
        return {}
    seen = set() if _seen is None else _seen
    if path in seen:
        return {}
    seen.add(path)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}

    unittest_modules = set()
    direct_bases = set()
    imported_bases = {}  # local_name -> (module_path_candidates, remote_name)
    modules = {}
    class_nodes = {}

    for node in tree.body:
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name == "unittest":
                    unittest_modules.add(item.asname or item.name)
                else:
                    modules[item.asname or item.name] = (item.name, 0)
        elif isinstance(node, ast.ImportFrom):
            if not node.level and node.module == "unittest":
                for item in node.names:
                    if item.name in UNITTEST_BASES:
                        direct_bases.add(item.asname or item.name)
            else:
                paths = _resolve_import_paths(path, node.module, node.level)
                if paths:
                    for item in node.names:
                        if item.name != "*":
                            imported_bases[item.asname or item.name] = (paths, item.name)
                            module = ".".join(filter(None, (node.module, item.name)))
                            modules[item.asname or item.name] = (module, node.level)
        elif isinstance(node, ast.ClassDef):
            class_nodes[node.name] = node

    known = set()
    memo = {}

    def is_unittest_base(expr):
        if isinstance(expr, ast.Name):
            if expr.id in direct_bases or expr.id in known:
                return True
            if expr.id in class_nodes:
                return resolves_to_testcase(expr.id)
            if expr.id in imported_bases:
                return resolves_imported(expr.id)
        elif isinstance(expr, ast.Attribute):
            module = ast.unparse(expr.value)
            if expr.attr in UNITTEST_BASES and module in unittest_modules:
                return True
            if module in modules:
                name = module + "." + expr.attr
                imported_bases[name] = (_resolve_import_paths(path, *modules[module]), expr.attr)
                return resolves_imported(name)
        return False

    def resolves_imported(local_name):
        if local_name in memo:
            return memo[local_name]
        memo[local_name] = False
        paths, remote_name = imported_bases[local_name]
        for candidate_path in paths:
            src = _read_python_source(root, candidate_path, manifest, edits)
            if src is None:
                continue
            remote_cases = _python_testcase_classes(
                candidate_path, src, root=root, manifest=manifest, edits=edits, _seen=set(seen), _depth=_depth + 1)
            if remote_name in remote_cases:
                memo[local_name] = True
                return True
        return False

    def resolves_to_testcase(name):
        if name in known:
            return True
        if name in memo:
            return memo[name]
        memo[name] = False
        node = class_nodes.get(name)
        if node is None:
            return False
        if any(is_unittest_base(base) for base in node.bases):
            known.add(name)
            memo[name] = True
            return True
        return False

    cases = {}
    for name, node in class_nodes.items():
        if resolves_to_testcase(name):
            cases[name] = [item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                           and item.name.startswith("test")]
    return cases


def _fixtures(tree):
    """Identify pytest fixture declarations by their import, without loading the project."""
    modules = {item.asname or item.name for node in tree.body if isinstance(node, ast.Import)
               for item in node.names if item.name == "pytest"}
    aliases = {item.asname or item.name for node in tree.body if isinstance(node, ast.ImportFrom)
               and not node.level and node.module == "pytest" for item in node.names if item.name == "fixture"}

    def is_fixture(node):
        if isinstance(node, ast.Call):
            node = node.func
        return ((isinstance(node, ast.Name) and node.id in aliases)
                or (isinstance(node, ast.Attribute) and node.attr == "fixture"
                    and isinstance(node.value, ast.Name) and node.value.id in modules))

    scopes = [("", tree)] + [(node.name, node) for node in tree.body if isinstance(node, ast.ClassDef)]
    return {(owner, fn.name) for owner, scope in scopes for fn in scope.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(map(is_fixture, fn.decorator_list))}


def _collected_methods(path, text, declarations, cases, known, native, new_file):
    """Use actual test owners first, then the discovery conventions of unittest and pytest."""
    tree = ast.parse(text)  # declarations already came from a successful parse
    fixtures = _fixtures(tree)
    removed = {target.id for node in tree.body if isinstance(node, ast.Delete)
               for target in node.targets if isinstance(target, ast.Name)}
    filename = PurePosixPath(path).name
    test_file = filename.startswith("test") or filename.endswith("_test.py")
    # A new test module with only unrecognised classes may be missing its TestCase base.
    # Do not let a different file supply the only proof that anything was collected.
    unreported = native and new_file and test_file and not cases and not any(known(owner) for owner, _ in declarations)
    for owner, name in declarations:
        if owner in cases and owner in removed:
            # A deleted TestCase base is discovered through its surviving concrete subclasses.
            children = [node.name for node in tree.body
                        if isinstance(node, ast.ClassDef) and node.name in cases and node.name not in removed
                        and any(isinstance(base, ast.Name) and base.id == owner for base in node.bases)]
            for child in children or [owner]:
                yield child, name
        elif owner in cases:
            yield owner, name
        elif (owner, name) in fixtures or filename == "conftest.py":
            continue
        elif known(owner):
            yield owner, name
        elif owner:
            if unreported or (owner.startswith("Test") and not (native and cases)):
                yield owner, name
        elif not native or (not cases and test_file):
            yield owner, name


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

    # Even an owner without dots can identify a flat pytest module. In that case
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
                cases = _python_testcase_classes(path, text, root=root, manifest=manifest, edits=edits)

                def known(owner):
                    return json_sha(["py-owner", path, owner]) in owner_hashes

                required_methods = sorted(set(_collected_methods(path, text, new_decls, cases, known, native, new_file)))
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
    if not UNIT_STEM.fullmatch(PurePosixPath(path).stem):
        return None
    return test_owner(path, text)


def integration_owners(path, text):
    """A Kotlin integration source may collect several top-level classes in one file."""
    if not is_integration_path(path):
        return ()
    if path.endswith(".kt") and INTEGRATION_PATH.fullmatch(path):
        from .technologies._jvm_methods import CLASS, NON_CODE, TEST, declarations

        code = NON_CODE.sub(" ", text)
        names = {declared_suite_name(name, code) or name for name in CLASS.findall(code)}
        methods = {owner: declarations(text, owner, surefire=False) for owner in names}
        # Only depart from the filename convention if every annotation has a verifiable owner and name.
        count = len(TEST.findall(code))
        if count and sum(map(len, methods.values())) == count:
            return sorted(owner for owner, found in methods.items() if found)
    owner = test_owner(path, text)
    return (owner,) if owner else ()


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
    return with_integration_reports(options, task, manifest, edits, result, records, additions)


def with_integration_reports(options, task, manifest, edits, explicit, records, additions=()):
    """Bind new or expanded JVM integration test classes to matching failsafe/integrationTest report groups."""
    red = options.get("red", {})
    if (not green_test_scope(task) or not selector_kind(red).declared_name
            or red.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT
            or red.get("report_identity", "default") != "default"):
        return explicit

    missing = {r["gate"] for r in records if r.get("passed") and r.get("missing")}
    checks = [check for check in options["checks"] if required(check, task)
              and check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
              and not ("java" in check and check["name"] in missing and not options["require_all_java_versions"])]
    integration_patterns = set(options.get("integration_reports", ()))
    result = explicit.copy()
    covered = {item.path for item in explicit}
    files = {(item.module, item.owner): item.path for item in explicit}
    for path in task.get("test_files") or ():
        if path in covered or (path not in additions and manifest.get(path, {}).get("kind", "M") != "M"):
            continue
        match = INTEGRATION_PATH.fullmatch(path) or UNIT.fullmatch(path)
        if not match or not (owners := integration_owners(path, edits.get(path) or "")):
            continue
        module = match[1] or ""
        groups = {
            report_key(check["name"], label)
            for check in checks
            for label, value in check.get("reports", {}).items()
            if (value in integration_patterns or INTEGRATION_PATTERN.search(value))
            and module_of(value, options["build_directories"]) == module
        }
        if not groups:
            continue
        for owner in owners:
            other = files.setdefault((module, owner), path)
            require(other == path, f"Ambiguous test class {owner} in {other} and {path}")
            result.update(RequiredClass(path, group, module, owner) for group in groups)
    return result


def require_mapped_jvm_tests(options, task, manifest, edits, additions, classes):
    """Fail clearly when a new/expanded JVM integration test class has no mapped report group."""
    red = options.get("red", {})
    if (not green_test_scope(task) or not selector_kind(red).declared_name
            or red.get("report_format", DEFAULT_FORMAT) != DEFAULT_FORMAT
            or red.get("report_identity", "default") != "default"):
        return
    covered = {item.path for item in classes}
    for path in task.get("test_files") or ():
        if path in covered or (path not in additions and manifest.get(path, {}).get("kind", "M") != "M"):
            continue
        if not is_integration_path(path):
            continue
        if integration_owners(path, edits.get(path) or ""):
            require(False,
                    f"CONFIGURATION_REQUIRED: No matching integration report for {path}. "
                    "Configure failsafe/integrationTest reports in [[quality.checks]] "
                    "or map the class in [[quality.test_classes]].")
