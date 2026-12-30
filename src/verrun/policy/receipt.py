"""The label on a delivery: which strictness was chosen, and which checks actually ran.

`stamp` compares the chosen gates with what the task did and returns a plain value for SUMMARY.md, the
JSON status and the commit or batch evidence. It never rounds up: a gate that asked for more than the run
did is listed under `shortfalls`, and `claim` is the name of a profile only when the run met every gate of
it. A light local run can therefore never be read as a strict one.

`ran` is what the task recorded, each key optional:
    plan: bool                  a plan stage ran
    plan_reviews: int           independent plan reviews that ended in approval
    verification: str           "green", "preserve" or "red"
    review: str                 "none", "same-provider" or "cross-provider"
    approvals: {kind: actor}    who gave each approval; OWNER for a person
    files: int, test_updates: int, skipped_tests: int, changelog: bool
A missing key is reported as unknown, never as passed.
"""
from .candidate import OWNER
from .strictness import PLANNING, PROFILES, REVIEW, VERIFICATION

UNKNOWN = "unknown"
LIGHT = "custom"


def _rank(order, value):
    return order.index(value) if value in order else -1


def _planning(ran):
    if "plan" not in ran:
        return UNKNOWN
    if not ran["plan"]:
        return "off"
    return "reviewed-plan" if ran.get("plan_reviews", 0) >= 2 else "plan"


def observed(ran):
    """What the task did, in the vocabulary of the gates."""
    approvals = ran.get("approvals")
    by_owner = sorted(kind for kind, actor in (approvals or {}).items() if actor == OWNER)
    return {
        "planning": _planning(ran),
        "verification": ran.get("verification", UNKNOWN),
        "review": ran.get("review", UNKNOWN),
        "owner_approvals": UNKNOWN if approvals is None else by_owner,
        "files": ran.get("files", UNKNOWN),
        "test_updates": ran.get("test_updates", UNKNOWN),
        "skipped_tests": ran.get("skipped_tests", UNKNOWN),
        "changelog": ran.get("changelog", UNKNOWN),
    }


def shortfalls(gates, ran, *, required=()):
    """Sentences, one for each gate the run did not meet or could not show. Empty when it met them all."""
    seen = observed(ran)
    found = []

    def below(gate, order):
        wanted, got = getattr(gates, gate), seen[gate]
        if got == UNKNOWN:
            found.append(f"{gate}: asked for {wanted}, and the task recorded none")
        elif _rank(order, got) < _rank(order, wanted):
            found.append(f"{gate}: asked for {wanted}, ran {got}")

    below("planning", PLANNING)
    below("verification", VERIFICATION)
    below("review", REVIEW)
    owners = seen["owner_approvals"]
    for kind in dict.fromkeys((*gates.ask_at(), *required)):
        if owners == UNKNOWN:
            found.append(f"approvals: the owner approves {kind}, and the task recorded no approvals")
        elif kind not in ran["approvals"] and not (kind == "scope" and "baseline" in ran["approvals"]):
            found.append(f"approvals: the owner approves {kind}, and the task recorded no such approval")
        elif kind not in owners and not (kind == "scope" and "baseline" in owners):
            found.append(f"approvals: the owner approves {kind}, and the run approved it")
    for key, limit in (("files", gates.max_files), ("test_updates", gates.max_test_updates)):
        owner_saw_scope = owners != UNKNOWN and ("scope" in owners or "baseline" in owners)
        if seen[key] == UNKNOWN:
            found.append(f"max_{key}: the task recorded no count")
        elif seen[key] > limit and not owner_saw_scope:
            found.append(f"max_{key}: {seen[key]} is over the limit of {limit}, and no owner approved the scope")
    if not gates.allow_skipped_tests:
        if seen["skipped_tests"] == UNKNOWN:
            found.append("allow_skipped_tests: skipped tests are not allowed, and the task recorded no count")
        elif seen["skipped_tests"]:
            found.append(f"allow_skipped_tests: {seen['skipped_tests']} tests were skipped")
    if gates.require_changelog and seen["changelog"] is not True:
        found.append("require_changelog: the delivery has no changelog line")
    return found


def stamp(gates, ran, *, required=()):
    """The label of one delivery. `claim` is what a reader may call the run."""
    required = [kind for kind in ("scope", "plan", "final") if kind in (required or ())]
    missing = shortfalls(gates, ran, required=required)
    if missing:
        claim = "unverified"
    else:
        claim = gates.profile if gates.profile in PROFILES else LIGHT
    return {"version": 1, "profile": gates.profile, "base": gates.base, "overrides": list(gates.overrides),
            "gates": {key: value for key, value in gates.as_dict().items()
                      if key not in {"profile", "base", "overrides"}},
            **({"required_approvals": required} if required else {}),
            "ran": observed(ran), "shortfalls": missing, "claim": claim}


def lines(label):
    """The label as Markdown lines for SUMMARY.md."""
    name = label["profile"]
    if label["overrides"]:
        name = f"{label['base']} with its own {', '.join(label['overrides'])}"
    gates, ran = label["gates"], label["ran"]
    out = ["## Strictness", "", f"- Chosen: {name}"]
    for key in ("planning", "verification", "review"):
        out.append(f"- {key.capitalize()}: asked for {gates[key]}, ran {ran[key]}")
    owners = ran["owner_approvals"]
    given = owners if owners == UNKNOWN else (", ".join(owners) or "none")
    out.append(f"- Approvals: {gates['approvals']}; given by the owner: {given}")
    if label.get("required_approvals"):
        out.append("- Required owner checkpoints: " + ", ".join(label["required_approvals"]))
    if label["shortfalls"]:
        out += ["- Not met:"] + [f"  - {item}" for item in label["shortfalls"]]
        out.append("- This delivery did not meet the strictness it was configured for.")
    elif label["claim"] in PROFILES:
        out.append(f"- Every gate of the {label['claim']} profile was met.")
    else:
        out.append("- Every chosen gate was met. The gates are the owner's own selection, not a named profile.")
    return out
