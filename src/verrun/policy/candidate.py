"""Pure candidate identity and approval actor constants."""
from ..kernel import json_sha

OWNER = "terminal owner"  # the actor of an approval a person gave at the terminal


def candidate_digest(data):
    """Bind the approved source, file contents and ownership of any derived edits."""
    value = {"baseline": data["baseline"]["fingerprint"], "edits": data["edits"]}
    if data.get("derived"):
        value["derived"] = data["derived"]
    return json_sha(value)
