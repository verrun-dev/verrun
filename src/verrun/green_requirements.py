"""Test discovery requirements shared by fresh GREEN builds and saved checkpoints.

The workflow supplies the approved manifest, writer changes and observed build records.
These decisions neither read the working tree nor change the task or its evidence.
"""
from . import class_evidence, feature_evidence
from .core import require
from .verification_coverage import INTEGRATION_GATE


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


def require_method_count(records):
    """The first baseline inventory carries the proof, including on a replay."""
    count = next((r["baseline_inventory"].get("new_test_methods") for r in records
                  if isinstance(r.get("baseline_inventory"), dict)), None)
    require(type(count) is int and count > 0,
            "MISSING_EVIDENCE: GREEN did not confirm a new test method for the proposed tests. "
            "Check test discovery, file names and required test reports before retrying.")


def require_mapped_jvm_tests(options, task, manifest, edits, additions, classes):
    """Reject unmapped JVM integration test classes on both fresh GREEN and replay."""
    feature_evidence.require_mapped_jvm_tests(options, task, manifest, edits, additions, classes)
