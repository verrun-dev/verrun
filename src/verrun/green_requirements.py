"""Test discovery requirements shared by fresh GREEN builds and saved checkpoints.

The workflow supplies the approved manifest, writer changes and observed build records.
These decisions neither read the working tree nor change the task or its evidence.
"""
from dataclasses import dataclass

from . import class_evidence, feature_evidence
from .test_selectors import PATH_IDENTITIES, reports_path
from .core import json_sha, require
from .verification_coverage import INTEGRATION_GATE


def require_planned_python_tests(declared, manifest, edits, proof):
    """When GREEN reports source paths, require a discovery in each promised new test module."""
    if not declared or not proof or not proof.get("has_origins"):
        return
    created = {entry["path"] for entry in declared if entry["change"] == "create"}
    reported = set(proof.get("added_origin_path_hashes") or ())
    for path in sorted(created.intersection(feature_evidence.new_python_tests(manifest, edits))):
        require(json_sha(["py-path", path]) in reported,
                f"MISSING_EVIDENCE: GREEN did not run a new test in the planned test file {path}.",
                code="missing_evidence")


def required_classes(options, task, manifest, edits, added_classes, records):
    """Combine configured classes and RED companions before inferring any remaining unit reports."""
    explicit = class_evidence.expected(options.get("test_classes"), task, manifest, added_classes)
    explicit.update(feature_evidence.companion_classes(options, task, manifest, edits))
    return feature_evidence.with_unit_reports(options, task, manifest, edits, explicit, records, added_classes)


def new_method_scope(task, manifest, additions, needs_method):
    """Count writer additions only, falling back to the declared files for a new file without edits."""
    if needs_method(task, manifest, additions):
        return {**task, "test_files": list(additions) or task["test_files"]}


def preserved_additions(records):
    """A build owns the inventory. A separate integration check may follow it."""
    found = [record for record in records if "baseline_inventory" in record]
    require(len(found) == 1 and found[0].get("gate") != INTEGRATION_GATE,
            "Preserve requires exactly one complete baseline test inventory from a build")
    inventory = found[0]["baseline_inventory"]
    added = inventory.get("added") if isinstance(inventory, dict) else None
    require(isinstance(added, dict) and inventory.get("reduced") == []
            and all(type(count) is int and count > 0 for count in added.values()),
            "Preserve requires the complete baseline test inventory without reduced test counts")
    return added


def reported_files(scope, manifest, identity, test_name):
    """Only require file-specific proof for new test files when the runner identifies source paths."""
    return sorted(path for path in scope["test_files"]
                  if manifest.get(path, {}).get("kind", "M") == "M"
                  and reports_path(identity, path) and test_name(path))


def require_method_count(records, *, each=(), scoped_files=None):
    """The first baseline inventory carries the proof, including on a replay."""
    inventory = next((r["baseline_inventory"] for r in records
                      if isinstance(r.get("baseline_inventory"), dict)), {})
    if each:
        require(inventory.get("reported_test_files") == each,
                "MISSING_EVIDENCE: missing test file proof for " + ", ".join(each), code="missing_evidence")
    count = inventory.get("new_test_methods")
    require(type(count) is int and count > 0,
            "MISSING_EVIDENCE: GREEN did not confirm a new test method for the proposed tests. "
            "Check test discovery, file names and required test reports before retrying.", code="missing_evidence")
    if scoped_files is not None:
        files = inventory.get("method_files")
        require(isinstance(files, list) and files and all(isinstance(path, str) for path in files)
                and files == sorted(set(files)) and len(files) <= count
                and set(files) <= set(scoped_files) and set(each) <= set(files),
                "MISSING_EVIDENCE: saved GREEN checkpoint lacks file-bound test method proof",
                code="missing_evidence")


def require_mapped_jvm_tests(options, task, manifest, edits, additions, classes):
    """Reject unmapped JVM integration test classes on both fresh GREEN and replay."""
    feature_evidence.require_mapped_jvm_tests(options, task, manifest, edits, additions, classes)


def source_targets(rule, sources):
    """New test files that a report can identify by package and method, or by qualified class."""
    kind = rule.get("report_format")
    if kind == "go_json":
        from .evidence.go_json import test_targets
        return {path: names for path, text in sources.items()
                if (names := test_targets(rule.get("source_prefix"), path, text))}
    if kind == "trx":
        from .evidence.trx import new_test_owners
        return {path: {(owner, None) for owner in owners} for path, text in sources.items()
                if path.endswith(".cs") and (owners := new_test_owners(text))}
    return {}


@dataclass(frozen=True)
class MethodProof:
    """One set of obligations for the fresh build and for every replay of its evidence."""
    scope: dict
    identity: str | None
    each: list
    targets: dict

    @property
    def scoped_files(self):
        return self.scope["test_files"] if self.identity in PATH_IDENTITIES or self.targets else None

    def verify(self, records):
        require_method_count(records, each=self.each, scoped_files=self.scoped_files)

    def record(self, inventory, baseline, candidate, classes, measure):
        count, files = measure(self.scope, baseline, candidate, classes=classes, each=self.each,
                               report_identity=self.identity, targets=self.targets)
        inventory["new_test_methods"] = count
        if self.each:
            inventory["reported_test_files"] = self.each
        if self.scoped_files is not None:
            inventory["method_files"] = files


def method_proof(task, scope, manifest, written, rule, test_name):
    """RED can select just one test. A later build still owes proof for new companion files."""
    identity = rule.get("report_identity")
    paths = scope["test_files"] if scope else [p for p in task.get("test_files", ()) if p in written]
    sources = {p: written[p] for p in paths if p in written and manifest.get(p, {}).get("kind", "M") == "M"
               and test_name(p)}
    targets = source_targets(rule, sources)
    each = sorted(targets) if targets else reported_files({"test_files": paths}, manifest, identity, test_name)
    if scope is None:
        if not each:
            return None
        scope = {**task, "test_files": each}
    return MethodProof(scope, identity, each, targets)
