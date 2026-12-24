"""Per-class discovery evidence for projects that declare a path-to-class convention."""
import json
from pathlib import PurePosixPath
import re
from typing import NamedTuple

from .core import atomic_write, json_sha, relative_path, require, safe_path, strings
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


def green_test_scope(task):
    """A GREEN-only change can need test discovery evidence regardless of its task label."""
    return task.get("verification") == "green" and task.get("kind") != "docs" and bool(task.get("test_files"))


def expected(rules, task, manifest, additions=()):
    """Bind new files and known method additions to their configured report groups."""
    red_feature = task.get("kind") == "feature" and task.get("verification") == "red"
    if not rules or not (green_test_scope(task) or red_feature):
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


def confirmed(required, baseline, candidate):
    """A moved report, another parameter or another module cannot supply a new method."""
    original = {method for group in baseline.values() for method in group}
    wanted = {item.identity for item in required}
    matches = {}
    for group in sorted({item.group for item in required}):
        for method, count in candidate.get(group, {}).items():
            if count > 0 and method not in original:
                key = group, method.module, method.owner.split("$", 1)[0]
                if key in wanted and key not in matches:
                    matches[key] = json_sha([method.module, method.owner, method.method])
    return {json_sha(item): matches[item.identity] for item in required if item.identity in matches}


def record(evidence, required, baseline, candidate):
    # Only hashes enter the checkpoint manifest. Never retain a report's raw method display name here.
    proof = confirmed(required, baseline, candidate)
    atomic_write(safe_path(evidence, PROOF), json.dumps(proof, sort_keys=True).encode())


def verify(evidence, required, edits):
    path = safe_path(evidence, PROOF)
    try:
        proof = json.loads(path.read_bytes()) if path.is_file() else {}
    except (OSError, ValueError, RecursionError):
        proof = {}
    missing = []
    for item in sorted(required):
        digest = proof.get(json_sha(item)) if isinstance(proof, dict) else None
        if item.path not in edits or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            missing.append(f"{item.path} ({item.group})")
    require(not missing, "MISSING_EVIDENCE: no new test method confirmed for " + ", ".join(missing)
            + ". Check class discovery, package, module and the configured report group.")
