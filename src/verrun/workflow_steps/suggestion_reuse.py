"""Whether a recorded, controller-checked suggestion can stand in for the refiner's model call.

Reuse is narrow on purpose: the request as it was registered, a bug fix or an improvement that stands
alone, a configured RED command, one test file and one production file, a configured pipeline and a title
that fits. `examine` asks those questions in that order and returns either what the workflow saves in place
of a refinement, or the reason the refiner is asked instead. A reason is only shown and stored: nothing here
loosens what a reuse needs.

Nothing here calls a model, saves state or moves a stage. The workflow comes in as `flow`, with what reads
the record (`find`) and what judges a specification (`validate`), so this module imports neither `workflow`
nor `suggest`. The source, the evidence and the record are checked by `find`, on the current baseline.
"""
from ..core import Blocked, safe_path, sha
from ..intake import HEADINGS, clean_title

KINDS = {"bug", "improvement"}  # the kinds a suggestion is made for


def allowed(stage, provider, retry_agent):
    """A suggestion is tried only for a task that was never refined, and never when the owner named a
    provider or asked for a fresh answer."""
    return stage == "BACKLOG" and not provider and not retry_agent


def registered_request(task, spec):
    """The request as the owner registered it, when the specification is still nothing else. None otherwise."""
    prefix = f"# {task['id']} · {task.get('title')}\n\n## Request\n\n"
    if not task.get("title") or not spec.startswith(prefix) or not spec.endswith("\n"):
        return None
    request = spec[len(prefix):-1]
    return request if sha(request.encode()) == task.get("intake_hash") else None


def one_test_one_production(files, rules):
    """The suggested files as (tests, implementation), or None unless they are at most three different
    files with exactly one writable test file and one writable production file among them."""
    tests = [path for path in files if rules.writable_test(path)]
    implementation = [path for path in files if path not in tests]
    if (len(files) > 3 or len(set(files)) != len(files) or len(tests) != 1
            or sum(rules.writable_production(path) for path in implementation) != 1):
        return None
    return tests, implementation


def refinement_details(item, manifest, tests, implementation, findings):
    """The refinement a suggestion stands for: ready, verified by RED, with the files it named as scope."""
    existing = [path for path in item["files"] if manifest.get(path, {}).get("kind") in {"F", "X"}]
    return {**item["analysis"], "outcome": "ready", "title": item["title"], "verification": "red",
            "paths": list(dict.fromkeys(item["paths"] + existing)), "findings": findings, "test_files": tests,
            "implementation_files": implementation, "test_updates": []}


def specification(task_id, title, request, item, findings):
    """The specification built from the request and the suggestion, with every required heading."""
    sections = {
        "Problem": "See the request under Requirements.",
        "User value": item["benefit"],
        "Current behavior": "\n".join(f"- {finding}" for finding in findings),
        "Desired behavior": "See the request under Requirements.",
        "Requirements": request,
        "Acceptance criteria": item["verification"],
        "Examples": "See the request and acceptance criteria.",
        "Scope": "\n".join(f"- `{path}`" for path in item["files"]),
        "Security and compatibility": "The suggest analysis assessed this scope as low risk.",
        "Dependencies": "No registered task dependencies.",
        "Out of scope": "See the request. Changes are limited to the files in the approved scope.",
        "Uncertainties": "Reproduce the reported behavior with the approved test before changing production code.",
    }
    return f"# {task_id} · {title}\n\n" + "\n\n".join(
        f"## {heading}\n\n{sections[heading]}" for heading in HEADINGS) + "\n"


def examine(flow, spec, *, find, validate):
    """(reused, refused) for the specification of a task that was never refined. At most one is set.

    reused: the specification, its validated refinement, the record it came from and the implementation files
    the suggestion named. refused: {"reason", "item"} when a recorded suggestion holds this exact request and
    is not reused, with the suggestion as the record kept it when its source and evidence held.
    find: suggest.matching_suggestion. validate: intake.validate_refinement."""
    task = flow.task
    request = registered_request(task, spec)
    if request is None:
        return None, None
    local = safe_path(flow.root, flow.cfg["verrun"]["local_directory"])
    baseline = flow.data["baseline"]
    seen = {}

    def refused(reason, item=None):
        return None, {"reason": reason, "item": item}

    eligible = (not task.get("imported") and not task.get("dependencies")
                and flow.cfg["quality"].get("red", {}).get("argv"))
    if task.get("kind") not in KINDS or not eligible:
        # Looked up only to say why: a task that cannot reuse a suggestion gets its evidence as leads at most.
        held = find(flow.root, flow.cfg, local, baseline, task.get("kind"), request, seen)
        if held or seen.get("reason"):
            return refused("task" if task.get("kind") in KINDS else "kind", held[0] if held else seen.get("item"))
        return None, None
    matched = find(flow.root, flow.cfg, local, baseline, task["kind"], request, seen)
    if not matched:
        return refused(seen["reason"], seen.get("item")) if seen.get("reason") else (None, None)
    item, record = matched
    scope = one_test_one_production(item["files"], flow.cfg["file_rules"])
    if scope is None:
        return refused("scope", item)
    tests, implementation = scope
    findings = list(dict.fromkeys(item["evidence"]))
    details = refinement_details(item, baseline["manifest"], tests, implementation, findings)
    if details["pipeline"] not in flow.cfg["pipelines"]:
        return refused("pipeline", item)
    try:
        title = clean_title(item["title"])
    except Blocked:
        return refused("title", item)
    try:
        content = specification(task["id"], title, request, item, findings)
        detail = validate(flow.root, flow.cfg, task, flow.chosen(details), content)
    except Blocked:
        return refused("specification", item)
    return (content, detail, record, implementation), None
