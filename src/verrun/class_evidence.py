"""Per-class discovery evidence for projects that declare a path-to-class convention."""
import json
from pathlib import PurePosixPath
import re
from typing import NamedTuple

from .kernel import Blocked, atomic_write, json_sha, relative_path, require, safe_path, strings
from .evidence import DEFAULT_FORMAT
from .evidence.groups import report_key


PROOF = "baseline-inventory/class-methods.json"


def validate(rules, checks):
    require(isinstance(rules, list), "quality.test_classes must be an array of tables")
    for rule in rules:
        keys = {"root", "suffixes", "check", "report"}
        require(isinstance(rule, dict) and keys <= set(rule) <= keys | {"module"},
                "Each test_classes entry needs root, suffixes, check, report and optionally module")
        root, suffixes = rule["root"], rule["suffixes"]
        require(relative_path(root).parts and root.isprintable() and not set(root) & set("*?[]"),
                "test_classes root must be a literal source folder")
        module = rule.get("module", "")
        require(module == "" or (relative_path(module).parts and root.startswith(module + "/")),
                "test_classes module must be a parent of root")
        require(strings(suffixes) and suffixes and len(set(suffixes)) == len(suffixes)
                and all(re.fullmatch(r"\w*\.\w+", s) for s in suffixes),
                "test_classes suffixes must be distinct literal file endings including the extension")
        name, report = rule["check"], rule["report"]
        require(isinstance(name, str) and name in checks and isinstance(report, str)
                and report in checks[name].get("reports", {}),
                "test_classes must name a configured check and one of its report groups")


class RequiredClass(NamedTuple):
    path: str
    group: str
    module: str
    owner: str

    @property
    def identity(self):
        return self.group, self.module, self.owner


class PossibleReport(RequiredClass):
    """An unconventional class can run in any one of its own module's report groups."""
    __slots__ = ()


def green_test_scope(task):
    """A GREEN-only change can need test discovery evidence regardless of its task label."""
    return task.get("verification") == "green" and task.get("kind") != "docs" and bool(task.get("test_files"))


class MissingTestMethod(Blocked):
    """A build passed, but the proposed test was not discovered."""


def class_test_scope(task):
    """Class discovery applies on both sides of a refactor, even without a RED selector."""
    return green_test_scope(task) or (task.get("kind") == "refactor" and task.get("verification") == "preserve"
                                      and bool(task.get("test_files")))


def expected(rules, task, manifest, additions=()):
    """Bind new files and known method additions to their configured report groups."""
    red_feature = task.get("kind") == "feature" and task.get("verification") == "red"
    if not rules or not (class_test_scope(task) or red_feature):
        return set()
    result, files = set(), {}
    for path in task.get("test_files", ()):
        if path not in additions and path in manifest and manifest[path].get("kind") != "M":
            continue
        for rule in rules:
            prefix = rule["root"] + "/"
            if not path.startswith(prefix) or not path.endswith(tuple(rule["suffixes"])):
                continue
            owner = ".".join(PurePosixPath(path[len(prefix):]).with_suffix("").parts)
            group = report_key(rule["check"], rule["report"])
            item = RequiredClass(path, group, rule.get("module", ""), owner)
            other = files.setdefault((item.module, owner), path)
            require(other == path, f"Ambiguous test class {owner} in {other} and {path}")
            result.add(item)
    return result


def method_key(group, module, owner, name):
    return json_sha(["jvm-v1", group, module, owner, name])


def confirmed(required, baseline, candidate, *, transferred=frozenset()):
    """Require a new method unless this exact destination was reconciled as an approved transfer."""
    original = {method for group in baseline.values() for method in group}
    wanted = {item.identity for item in required}
    jvm = {item.identity for item in required if item.path.endswith((".java", ".kt"))}
    matches, methods, spellings = {}, set(), set()
    for group in sorted({item.group for item in required}):
        inventory = candidate.get(group, {})
        exact = getattr(inventory, "spellings", {})
        for method, count in inventory.items():
            if count > 0 and (method not in original or (group, method) in transferred):
                key = group, method.module, method.owner.split("$", 1)[0]
                if key in wanted and key not in matches:
                    matches[key] = json_sha([method.module, method.owner, method.method])
                if key in jvm:
                    methods.add(method_key(group, method.module, method.owner, method.method))
                    # An identifier-shaped internal Kotlin name can lose its JVM parameter
                    # suffix in the logical inventory. Keep proof of a truly bare name too.
                    if "$" in method.method and not exact.get(method):
                        spellings.add(method_key(group, method.module, method.owner, method.method))
                    for spelling in exact.get(method, ()):
                        spellings.add(method_key(group, method.module, method.owner, spelling))
    proof = {json_sha(item): matches[item.identity] for item in required if item.identity in matches}
    if methods:
        proof["methods-v1"] = sorted(methods)
    if spellings:
        proof["spellings-v1"] = sorted(spellings)
    return proof


def saved_hashes(proof, key):
    saved = proof.get(key)
    valid = isinstance(saved, list) and all(isinstance(h, str) and re.fullmatch("[a-f0-9]{64}", h) for h in saved)
    return set(saved) if valid else set()


def record(evidence, required, baseline, candidate, *, transferred=frozenset()):
    # Only hashes enter the checkpoint manifest. Never retain a report's raw method display name here.
    proof = confirmed(required, baseline, candidate, transferred=transferred)
    atomic_write(safe_path(evidence, PROOF), json.dumps(proof, sort_keys=True).encode())


def verify(evidence, required, edits, *, options, sources):
    path = safe_path(evidence, PROOF)
    try:
        proof = json.loads(path.read_bytes()) if path.is_file() else {}
    except (OSError, ValueError, RecursionError):
        proof = {}

    def observed(item):
        digest = proof.get(json_sha(item)) if isinstance(proof, dict) else None
        return item.path in edits and isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest)

    verified = {item for item in required if observed(item)}
    found = {(item.path, item.module, item.owner) for item in verified}
    missing = [f"{item.path} ({item.group})" for item in sorted(set(required) - verified)
               if not isinstance(item, PossibleReport) or (item.path, item.module, item.owner) not in found]
    if missing:
        raise MissingTestMethod("MISSING_EVIDENCE: no new test method confirmed for " + ", ".join(missing)
                                + ". Check class discovery, package, module and the configured report group.",
                                code="missing_evidence")

    if not sources or options.get("red", {}).get("report_identity", "default") != "default":
        return
    from .evidence.inventory import IDENTIFIER, logical_name
    from .technologies._jvm_methods import additions as method_additions

    patterns = {report_key(check["name"], label): pattern for check in options["checks"]
                if check.get("report_format", DEFAULT_FORMAT) == DEFAULT_FORMAT
                for label, pattern in check.get("reports", {}).items()}
    hashes = saved_hashes(proof, "methods-v1")
    spellings = saved_hashes(proof, "spellings-v1")
    for item in sorted(verified):
        if item.path not in sources or item.group not in patterns:
            continue
        before, after = sources[item.path]
        module = item.module if item.path.endswith(".kt") else ""
        additions = method_additions(before, after, item.owner, patterns[item.group], kotlin_module=module)
        for owner, name, aliases in additions:
            label, names = (name, (name,)) if IDENTIFIER.fullmatch(name) else ("<backtick method>", (name, name + "()"))
            # A quoted literal may look like a parameter suffix. Its full spelling
            # must then be present AND the logical method can still only be used once.
            match = None
            for spelling in (*names, *aliases):
                logical = logical_name(spelling)
                exact = logical != spelling or (spelling in aliases and IDENTIFIER.fullmatch(logical))
                if exact and method_key(item.group, item.module, owner, spelling) not in spellings:
                    continue
                key = method_key(item.group, item.module, owner, logical)
                if key in hashes:
                    match = key
                    break
            if match is None:
                raise MissingTestMethod(
                    f"MISSING_EVIDENCE: GREEN did not confirm the new test method {owner}.{label} "
                    f"in module {item.module or '<root>'}, report group {item.group} ({item.path}).",
                    code="missing_evidence")
            hashes.remove(match)
