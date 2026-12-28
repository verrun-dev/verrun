"""Give a planner the approved file operations and one bounded chance to correct its declaration."""
from copy import deepcopy
import json

from . import call_budget, progress
from .core import require
from .intake import PLAN_FILES


def operations(flow):
    """Group the actual write grant by operation. Read access alone never enters these groups."""
    manifest = flow.data.get("baseline", {}).get("manifest", {})
    updated = flow.updated_paths()
    groups = {}
    for key, existing in (("implementation_files", "modify"), ("test_files", "add_tests")):
        for path in flow.task.get(key) or ():
            change = "create" if manifest.get(path, {}).get("kind", "M") == "M" else existing
            groups.setdefault(change, []).append(path)
            if change == "add_tests" and path in updated:
                groups.setdefault("change_tests", []).append(path)
    return groups


def schema(flow):
    """One branch per operation, including only its paths. An empty array still permits SCOPE_REQUIRED."""
    definition = deepcopy(PLAN_FILES)
    options = []
    for change, paths in operations(flow).items():
        option = deepcopy(definition["items"])
        option["properties"]["path"]["enum"] = paths
        option["properties"]["change"]["enum"] = [change]
        options.append(option)
    if options:
        definition["items"] = options[0] if len(options) == 1 else {"anyOf": options}
    else:
        definition["maxItems"] = 0
    return definition


def repair(flow, item, stage, role, context):
    """Retry only a validly shaped declaration. Never derive a grant from the rejected plan.

    Keep the original stage and review context, so SCOPE_REQUIRED returns to the same planning
    step after the owner approves. The normal call ledger, source checks and reviews still apply.
    """
    files = item.get("plan_files")
    if files is None:  # Older answers without a declaration still undergo the prose checks.
        return item
    groups = operations(flow)
    invalid = [entry for entry in files if entry["path"] not in groups.get(entry["change"], ())]
    if not invalid and files:
        return item
    if (flow.auto and not flow.data.get("plan_scope_repair") and flow.has_approval("baseline")
            and flow.data.get("model_calls") is not None and call_budget.next_call(flow, stage, role) is None):
        flow.keep_round(1 + len(flow.review_roles()))
        addition = flow.wording("plan-scope-repair", rejected=json.dumps(invalid, ensure_ascii=False),
                                plan=flow.read_artifact(item["artifact"]))
        progress.say("[VERRUN] The plan declared an invalid file operation. Asking for one correction "
                     "within the approved scope or a precise request for additional scope.")
        # Persist before starting the model so an interrupted call cannot buy another repair on resume.
        flow.data["plan_scope_repair"] = {"stage": stage, "rejected": item["artifact"]}
        flow.state.save()
        corrected = flow._invoke(stage, role, context={**(context or {}), "Plan correction": addition},
                                 because="the plan needs a valid declaration of its approved files")
        require(corrected.get("plan_files"), "A repaired plan must declare its files before review")
        item, files = corrected, corrected["plan_files"]
    # Providers may treat the schema as advice. Keep the existing detailed stop for an unknown file or
    # replacement of old test lines. Also reject a known path paired with the wrong operation.
    tests, production = flow.task.get("test_files") or [], flow.task.get("implementation_files") or []
    flow.stop_on_declared_files(files, tests, production, [*tests, *production])
    require(all(entry["path"] in groups.get(entry["change"], ()) for entry in files),
            "The declared plan operation does not match the approved file. No review was started.")
    return item
