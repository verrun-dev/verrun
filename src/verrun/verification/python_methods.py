"""Prove that every new or updated Python test ran in the full build.

The proof comes from the test inventories of the original and the candidate and is saved beside the GREEN checkpoint,
as hashes only. A replay holds the saved proof to the same rules as the build held its reports.
"""
from functools import partial
import json
from pathlib import PurePosixPath

from ..kernel import atomic_write, json_sha, require, safe_path
from ..quality import python_report_modules
from ..rules import python_scopes


PYTHON_PROOF = "baseline-inventory/python-methods.json"
# The hash lists of a saved proof and what each hash starts with. An origin is a test reported with its file, a dotted
# owner a Python module or class reported without one. Tasks have proofs saved in this form: change neither side.
TAGS = {
    "owner_hashes": "py-owner",
    "added_origin_hashes": "py-method",
    "added_origin_path_hashes": "py-path",
    "current_origin_hashes": "py-method",
    "added_dotted_owner_hashes": "py-dotted-owner",
    "added_dotted_method_hashes": "py-dotted-method",
    "added_bare_method_hashes": "py-bare-method",
}


def _key(field, identity):
    return json_sha([TAGS[field], *identity])


def _dotted(*parts):
    return ".".join(filter(None, parts))


def _is_new(manifest, path):
    return manifest.get(path, {}).get("kind", "M") == "M"


def _python_paths(edits, updates):
    return sorted({path for path in (*edits, *(item["path"] for item in updates)) if path.endswith(".py")})


def new_python_tests(manifest, edits):
    """Standard discovery names only. Existing files, helpers and approved replacements retain their own checks."""
    return {path: text for path, text in edits.items()
            if path.endswith(".py") and _is_new(manifest, path)
            and (PurePosixPath(path).name.startswith("test") or path.endswith("_test.py"))}


def _extract_python_proof(baseline, candidate):
    """Normalize baseline/candidate Python inventories to SHA-256 hashes only (no raw method names)."""
    def methods(groups, *, with_file):
        return {method for group in groups.values() for method, count in group.items()
                if count > 0 and method.owner.endswith(".py") == with_file}

    def origins(groups):
        return {("/".join(filter(None, (method.module, method.owner))), method.method)
                for method in methods(groups, with_file=True)}

    def dotted(groups):
        # Reports written in a module use names relative to that module's root.
        return {(_dotted(method.module.replace("/", "."), method.owner), method.method)
                for method in methods(groups, with_file=False)}

    old, current = origins(baseline), origins(candidate)
    old_dotted, current_dotted = dotted(baseline), dotted(candidate)
    added, added_dotted = current - old, current_dotted - old_dotted
    identities = {
        "owner_hashes": {(path, name.rpartition(".")[0]) for path, name in old | current},
        "added_origin_hashes": added,
        "added_origin_path_hashes": [(path,) for path, _ in added],
        "current_origin_hashes": current,
        "added_dotted_owner_hashes": {(owner,) for owner, _ in added_dotted},
        "added_dotted_method_hashes": added_dotted,
        "added_bare_method_hashes": [(name,) for _, name in added_dotted],
    }
    return {
        "version": 1,
        "native": any("." in name for _, name in current),
        "has_origins": bool(current),
        "has_dotted_owners": any("." in owner for owner, _ in old_dotted | current_dotted),
        **{field: sorted(_key(field, identity) for identity in found) for field, found in identities.items()},
    }


def record_python_proof(evidence, proof):
    """Save hashed Python discovery evidence alongside the GREEN checkpoint."""
    atomic_write(safe_path(evidence, PYTHON_PROOF), json.dumps(proof, sort_keys=True).encode())


class _Reported:
    """What a full build reported about Python tests, as far as its proof tells."""

    def __init__(self, proof):
        self.has_origins = bool(proof.get("has_origins"))
        self.native = bool(proof.get("native"))
        self.has_dotted_owners = bool(proof.get("has_dotted_owners"))
        self.hashes = {field: set(proof.get(field) or ()) for field in TAGS}

    def found(self, field, identities):
        return {_key(field, identity) for identity in identities} & self.hashes[field]

    def has(self, field, *identity):
        return bool(self.found(field, [identity]))


def _read_python_source(root, manifest, edits, path):
    """The candidate's text of a module that a test file imports, or None when the candidate does not have it."""
    if path in edits:
        return edits[path]
    if root is None or _is_new(manifest, path):
        return None
    try:
        target = safe_path(root, path)
        return target.read_text(encoding="utf-8") if target.is_file() else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _declared_tests(text):
    return {(owner, name) for owner, scope in (python_scopes(text) or {}).items()
            for name, (direct, _) in scope["defined"].items() if direct and name.startswith("test")}


def _new_tests(path, before, text, read_source, reported, new_file):
    """The (class, method) pairs a change adds to one file and a runner collects."""
    from ..technologies._python_discovery import collected_methods

    declared = sorted(_declared_tests(text) - _declared_tests(before))
    if not declared and not new_file:  # a new file may inherit all its tests from another one
        return []
    known = partial(reported.has, "owner_hashes", path)
    return sorted(set(collected_methods(path, text, declared, read_source, known, reported.native, new_file)))


def _confirm_in_file(path, required, reported):
    """The reports name the file of each test. A report that leaves out the class proves the file only."""
    for owner, name in required:
        if not owner or reported.native or reported.has("owner_hashes", path, owner):
            method = _dotted(owner, name)
            require(reported.has("added_origin_hashes", path, method),
                    f"MISSING_EVIDENCE: GREEN did not confirm a new test method in {path}: {method}")
    # Prevent sibling-file masking when a new test file declares tests under a base or test class.
    require(not required or reported.has("added_origin_path_hashes", path),
            f"MISSING_EVIDENCE: GREEN did not confirm any executed new test in {path}. "
            "Check test discovery, base classes and runner patterns.")


def _confirm_by_name(path, required, reported, by_owner, seen):
    """The reports name no file. Each result then proves one test, and seen holds which one across the files."""
    modules = python_report_modules(path)
    for owner, name in required:
        method = _dotted(owner, name)
        if by_owner:
            # Some reporters give only the module. Once the class is identified,
            # a module function with the same name cannot stand in for its method.
            classes = [f"{module}.{owner}" for module in modules if owner]
            owners = [item for item in classes if reported.has("added_dotted_owner_hashes", item)]
            matches = reported.found("added_dotted_method_hashes", [(item, name) for item in owners or modules])
        else:
            matches = reported.found("added_bare_method_hashes", [(name,)])
        require(matches, f"MISSING_EVIDENCE: GREEN did not confirm a new test method in {path}: {method}")
        for key in matches:
            prior = seen.setdefault(key, (path, method))
            require(prior == (path, method),
                    f"MISSING_EVIDENCE: GREEN report cannot distinguish {prior[0]}:{prior[1]} from {path}:{method}")


def _confirm_updates(path, before, updates, reported):
    """An approved change entirely inside one direct test body needs that test to run."""
    from ..technologies._python_discovery import direct_cases

    # Approved anchors are unique whole lines in the original. Fixtures and shared helpers are left alone.
    source = "\n" + before + "\n"
    tests = [(f"{owner}.{method.name}", method)
             for owner, methods in direct_cases(before).items() for method in methods]
    for item in updates:
        anchor = item["before"].removesuffix("\n")
        start = source.find("\n" + anchor + "\n")
        if start < 0:
            continue
        first = source.count("\n", 0, start + 1)
        last = first + anchor.count("\n")
        for name, method in tests:
            if method.lineno < first and last <= method.end_lineno:
                require(reported.has("current_origin_hashes", path, name),
                        f"MISSING_EVIDENCE: GREEN did not run the updated test in {path}: {name}")


def _check_python_with_proof(root, manifest, edits, proof, updates=(), written=None):
    paths = _python_paths(edits, updates)
    reported, seen = _Reported(proof), {}
    read_source = partial(_read_python_source, root, manifest, {**(written or {}), **edits})
    # Even an owner without dots can identify a flat Python module. In that case
    # never let the same bare method name stand in for another file's report.
    by_owner = reported.has_dotted_owners or any(
        reported.has("added_dotted_owner_hashes", module) for path in paths for module in python_report_modules(path))
    for path in paths:
        new_file = _is_new(manifest, path)
        before = "" if new_file else safe_path(root, path).read_text()
        if path in edits:
            required = _new_tests(path, before, edits[path], read_source, reported, new_file)
            if reported.has_origins:
                _confirm_in_file(path, required, reported)
            else:
                _confirm_by_name(path, required, reported, by_owner, seen)
        changed = [item for item in updates if item["path"] == path]
        if changed and reported.native:
            _confirm_updates(path, before, changed, reported)


def check_python_methods(root, manifest, edits, baseline, candidate, updates=(), *, evidence=None):
    """Bind direct, indirect and standalone Python test additions and replacements to exact origins."""
    proof = _extract_python_proof(baseline, candidate)
    _check_python_with_proof(root, manifest, edits, proof, updates=updates)
    if evidence is not None:
        record_python_proof(evidence, proof)


def verify_python_proof(evidence, root, manifest, edits, updates=(), *, written=None):
    """Re-verify saved Python method proof using the exact same rules as a fresh GREEN build.

    A fresh build ends with this check too. written holds every test file of the change: a file outside edits is read
    when a new test imports it, but needs no result of its own."""
    if not _python_paths(edits, updates):
        return
    path = safe_path(evidence, PYTHON_PROOF)
    try:
        proof = json.loads(path.read_bytes()) if path.is_file() else None
    except (OSError, ValueError, RecursionError):
        proof = None
    require(isinstance(proof, dict) and proof.get("version") == 1,
            "MISSING_EVIDENCE: saved GREEN checkpoint lacks Python per-file test proof. Rerun GREEN.")
    _check_python_with_proof(root, manifest, edits, proof, updates, written)
    return proof
