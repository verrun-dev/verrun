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
A missing or malformed fact is reported as unknown, never as passed. Nothing else is taken from `ran`: no
free text from a task reaches the label, so its lines hold only the words of this module.

The caller vouches for the facts. This module cannot see whether two plan reviewers were independent.
"""
from .candidate import OWNER
from .strictness import PLANNING, PROFILES, REVIEW, VERIFICATION

UNKNOWN = "unknown"
CUSTOM = "custom"
KINDS = ("baseline", "scope", "plan", "final")


def _choice(order, value):
    return value if isinstance(value, str) and value in order else UNKNOWN


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else UNKNOWN


def _flag(value):
    return value if isinstance(value, bool) else UNKNOWN


def _planning(ran):
    plan, reviews = _flag(ran.get("plan")), _count(ran.get("plan_reviews"))
    if plan == UNKNOWN:
        return UNKNOWN
    if not plan:
        return "off"
    return "reviewed-plan" if reviews != UNKNOWN and reviews >= 2 else "plan"


def _approvals(ran):
    """The recorded approvals by known kind, or None when the task recorded none at all."""
    given = ran.get("approvals") if isinstance(ran, dict) else None
    return {kind: given[kind] for kind in KINDS if kind in given} if isinstance(given, dict) else None


def observed(ran):
    """What the task did, in the vocabulary of the gates. Plain JSON values only."""
    ran = ran if isinstance(ran, dict) else {}
    approvals = _approvals(ran)
    return {
        "planning": _planning(ran),
        "verification": _choice(VERIFICATION, ran.get("verification")),
        "review": _choice(REVIEW, ran.get("review")),
        "owner_approvals": UNKNOWN if approvals is None else sorted(k for k, actor in approvals.items() if actor == OWNER),
        "files": _count(ran.get("files")),
        "test_updates": _count(ran.get("test_updates")),
        "skipped_tests": _count(ran.get("skipped_tests")),
        "changelog": _flag(ran.get("changelog")),
    }


def _has(kinds, kind):
    """An approval of the scope is stored as "baseline"."""
    return kind in kinds or kind == "scope" and "baseline" in kinds


def shortfalls(gates, ran, *, required=()):
    """Sentences, one for each gate the run did not meet or could not show. Empty when it met them all."""
    seen = observed(ran)
    found = []
    for gate, order in (("planning", PLANNING), ("verification", VERIFICATION), ("review", REVIEW)):
        wanted, got = getattr(gates, gate), seen[gate]
        if got == UNKNOWN:
            found.append(f"{gate}: asked for {wanted}, and the task recorded none")
        elif order.index(got) < order.index(wanted):
            found.append(f"{gate}: asked for {wanted}, ran {got}")
    recorded = _approvals(ran)
    owners = () if recorded is None else seen["owner_approvals"]
    optional = ("plan",) if gates.approvals == "manual" and seen["planning"] in ("plan", "reviewed-plan") else ()
    for kind in dict.fromkeys((*gates.ask_at(), *optional, *required)):
        if recorded is None:
            found.append(f"approvals: the owner approves {kind}, and the task recorded no approvals")
        elif not _has(recorded, kind):
            found.append(f"approvals: the owner approves {kind}, and the task recorded no such approval")
        elif not _has(owners, kind):
            found.append(f"approvals: the owner approves {kind}, and the run approved it")
    for key, limit in (("files", gates.max_files), ("test_updates", gates.max_test_updates)):
        if seen[key] == UNKNOWN:
            found.append(f"max_{key}: the task recorded no count")
        elif seen[key] > limit and not _has(owners, "scope"):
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
    """The label of one delivery. `claim` is what a reader may call the run.

    A profile is named only when the gates are exactly that profile's, whatever name they carry.
    """
    required = [kind for kind in ("scope", "plan", "final") if kind in (required or ())]
    missing = shortfalls(gates, ran, required=required)
    profile = gates.profile if PROFILES.get(gates.profile) == gates else CUSTOM
    return {"version": 1, "profile": profile, "base": gates.base, "overrides": list(gates.overrides),
            "gates": {key: value for key, value in gates.as_dict().items()
                      if key not in {"profile", "base", "overrides"}},
            **({"required_approvals": required} if required else {}),
            "ran": observed(ran), "shortfalls": missing, "claim": "unverified" if missing else profile}


def engine_lines(approvals):
    """Which engine and prompts were in force at each approval, as Markdown lines. None recorded, no lines."""
    held = {}
    for kind in KINDS:
        engine = (approvals.get(kind) or {}).get("engine")
        if isinstance(engine, dict):
            shown = " · ".join([f"Verrun {engine.get('version', UNKNOWN)}", *(
                f"{name} {engine.get(name, UNKNOWN)}" for name in ("security", "evidence", "prompts"))])
            held.setdefault(shown, []).append("scope" if kind == "baseline" else kind)
    if not held:
        return []
    return ["## Engine", "", *(f"- At approval of {', '.join(kinds)}: {shown}" for shown, kinds in held.items())]


def lines(label):
    """The label as Markdown lines for SUMMARY.md."""
    name = label["profile"]
    if label["overrides"]:
        name = f"{CUSTOM}, from {label['base']} with its own {', '.join(label['overrides'])}"
    gates, ran = label["gates"], label["ran"]
    out = ["## Strictness", "", f"- Chosen: {name}"]
    for key in ("planning", "verification", "review"):
        out.append(f"- {key.capitalize()}: asked for {gates[key]}, ran {ran[key]}")
    owners = ran["owner_approvals"]
    given = owners if owners == UNKNOWN else (", ".join(owners) or "none")
    out.append(f"- Approvals: {gates['approvals']}; given by the owner: {given}")
    if label.get("required_approvals"):
        out.append("- Required owner checkpoints: " + ", ".join(label["required_approvals"]))
    out.append(f"- Size: {ran['files']} files (limit {gates['max_files']}), {ran['test_updates']} changed test "
               f"places (limit {gates['max_test_updates']}), {ran['skipped_tests']} skipped tests")
    over = any(ran[key] != UNKNOWN and ran[key] > gates[f"max_{key}"] for key in ("files", "test_updates"))
    if over and owners != UNKNOWN and _has(owners, "scope"):
        out.append("- The owner approved a scope over the limit.")
    if label["shortfalls"]:
        out += ["- Not met:"] + [f"  - {item}" for item in label["shortfalls"]]
        out.append("- This delivery did not meet the strictness it was configured for.")
    elif label["claim"] in PROFILES:
        out.append(f"- Every gate of the {label['claim']} profile was met.")
    else:
        out.append("- Every chosen gate was met. The gates are the owner's own selection, not a named profile.")
    return out
