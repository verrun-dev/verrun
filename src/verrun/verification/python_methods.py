"""Prove that every new or updated Python test ran in the full build.

The proof comes from the test inventories of the original and the candidate and is saved beside the GREEN checkpoint,
as hashes only. A replay holds the saved proof to the same rules as the build held its reports.
"""
import json
from pathlib import PurePosixPath

from ..kernel import atomic_write, json_sha, require, safe_path
from ..quality import python_report_modules
from ..rules import python_scopes


PYTHON_PROOF = "baseline-inventory/python-methods.json"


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
    from ..technologies._python_discovery import collected_methods, direct_cases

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
    return proof
