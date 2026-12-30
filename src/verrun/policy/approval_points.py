"""Project-wide decisions. A command may add to the list of owner approvals."""
from ..kernel.errors import require
from . import owner_stops, strictness

POINTS = ("scope", "plan", "final")


def gates(cfg):
    # No section preserves pre-profile behaviour, including headless --auto.
    return strictness.resolve(cfg["strictness"]) if "strictness" in cfg else None


def with_local(shared, local):
    require(isinstance(local, dict), "Local [strictness] must be a table")
    floor = strictness.resolve(shared) if shared is not None else None
    table = local if "profile" in local else {**(shared or {}), **local}
    choice = strictness.resolve(table)
    if floor:
        require(strictness.at_least(choice, floor),
                "Personal [strictness] cannot lower the project's requirements")
    return table


def validate(cfg):
    choices = cfg["verrun"].get("ask_at", [])
    require(isinstance(choices, list) and all(name in POINTS for name in choices)
            and len(set(choices)) == len(choices),
            'Set [verrun] ask_at to a list of distinct approvals from "scope", "plan", "final"')
    choice = gates(cfg)
    if choice or "plan" in choices:
        require(any(eligible(cfg, p) for p in cfg["pipelines"].values()),
                "No pipeline meets the project's plan or review requirements. Check [pipelines] and [strictness].")


def required_points(cfg):
    points = set(cfg.get("verrun", {}).get("ask_at", ()))
    if choice := gates(cfg):
        points.update(choice.ask_at())
    return tuple(name for name in POINTS if name in points)


def required(cfg, kind):
    # At an actual plan checkpoint manual approval applies even when the profile permits Fast.
    if kind == "plan" and (choice := gates(cfg)) and choice.approvals == "manual":
        return True
    return ("scope" if kind == "baseline" else kind) in required_points(cfg)


def eligible(cfg, pipeline):
    if "plan" in required_points(cfg) and not pipeline.get("plan", True):
        return False
    choice = gates(cfg)
    return not choice or choice.accepts_pipeline(pipeline)


def identity(cfg):
    # Same semantics in the task's binding, the queue's setup digest and the receipt.
    result = {}
    if choice := gates(cfg):
        result["strictness"] = {"profile": choice.base, **{k: getattr(choice, k) for k in choice.overrides}}
    if points := required_points(cfg):
        result["required_approvals"] = list(points)
    return result


def remember(cfg, data):
    for name in ("required_approvals", "strictness"):
        data.pop(name, None)
    data.update(identity(cfg))


def limit(cfg, default):
    choice = gates(cfg)
    if not choice:
        return default
    return choice.max_files if choice.approvals == "autonomous" else min(choice.max_files, default)


def permits_updates(cfg, updates):
    choice = gates(cfg)
    return bool(choice and "changed_test_lines" in owner_stops.waived(choice, test_updates=len(updates)))


def check(cfg, pipeline, detail, *, final_edits=None):
    require(eligible(cfg, pipeline),
            "Project policy requires a different plan or review pipeline. Omit --pipeline or choose a compatible one.")
    choice = gates(cfg)
    if choice and detail.get("outcome", "ready") == "ready":
        require(choice.accepts_verification(detail.get("verification", "red")),
                f"Project policy requires at least {choice.verification} verification")
        if choice.require_changelog:
            require("CHANGELOG.md" in detail.get("implementation_files", ()),
                    "Project policy requires CHANGELOG.md in scope. Make it writable and include it in the request.")
            if final_edits is not None:
                require(bool(final_edits.get("CHANGELOG.md")), "Project policy requires a CHANGELOG.md entry")


def changelog_entry(diff):
    """Only added content from the dedicated CHANGELOG.md diff counts, never a header or a deletion."""
    return any(line.startswith("+") and not line.startswith("+++ ")
               and line[1:].strip(" \t#*-") for line in diff.splitlines())
