"""Pure candidate identity and approval actor constants."""
from ..kernel import json_sha

OWNER = "terminal owner"  # the actor of an approval a person gave at the terminal


def candidate_digest(data):
    """Bind the approved source, file contents and ownership of any derived edits."""
    value = {"baseline": data["baseline"]["fingerprint"], "edits": data["edits"]}
    if data.get("derived"):
        value["derived"] = data["derived"]
    for key in ("delete_files", "test_moves"):
        if (data.get("refinement") or {}).get(key):
            value[key] = data["refinement"][key]
    return json_sha(value)


def deleted_files(data):
    """Only explicitly approved removals with an empty writer result are deletions."""
    declared = (data.get("refinement") or {}).get("delete_files", ())
    return frozenset(name for name in declared if data.get("edits", {}).get(name) == "")
