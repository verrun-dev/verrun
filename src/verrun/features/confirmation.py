"""Present one terminal decision for the whole managed feature, including its policy floor."""
from .. import progress
from ..cli_commands import automatic_run
from ..feature_plan import pinned_preserve
from ..kernel.errors import require
from ..cli_commands.approval_summary import scheduled
from ..policy.workflow_choice import resolve


def attended_runner(cfg, args, target=None):
    """Select the route before asking, never in response to a failed check."""
    from ..verification import isolated_java
    batch = getattr(args, "attended_batch", None)
    if batch and isolated_java.needs_local_builds(cfg["quality"], target):
        return batch
    return None


LOCAL_NOTICE = ("No offline tools for the private clone. Local checks require permission to run "
                "outside the OS sandbox with your account's permissions. Only continue for a trusted project.")


def minimum_proof(cfg, part, kind=None):
    # Before registration use the request kind. On resume recover it from the pinned tasks.
    task_kind = kind or cfg["tasks"][part["id"]]["kind"]
    choice = resolve(cfg, task_kind, deletes=bool(part.get("deletes") or part.get("delete_files")),
                     preserve=pinned_preserve(part))
    return choice.verification.upper()


def _requirements(cfg, kind, parts):
    proof = {}
    for part in parts:
        proof.setdefault(minimum_proof(cfg, part, kind), []).append(part["id"])
    selected = cfg["verrun"].get("preferred_pipeline", "auto")
    yield f"Workflow preference: {selected} · scheduled owner approvals per part: {scheduled(cfg)}"
    if len(proof) == 1:
        yield f"Minimum proof: {next(iter(proof))} for every part. Risk can add a plan or approvals."
    else:
        for mode, keys in proof.items():
            yield f"Minimum proof: {mode} for {', '.join(keys)}"


def confirm(ask, cfg, key, parts, path, *, kind=None, files=(), resume=False, checkpoint=None,
            title=None, branch=None, attended=False, batch=None, pending=()):
    require(ask is not None, "Run this feature in an interactive terminal to confirm the plan and final build")
    lines = [f"{len(parts)} {'part' if len(parts) == 1 else 'parts'} · --auto in a private clone"]
    if title:
        from ..log_safety import diagnostic_line
        lines.insert(0, diagnostic_line(title))
    if checkpoint:
        lines.append(checkpoint)
    lines.extend(_requirements(cfg, kind, parts))
    if files:
        lines.append("  Create and commit the new module first: " + ", ".join(files))
    for part in parts:
        title = part.get("title") or cfg["tasks"][part["id"]]["title"]
        lines.append(f"  {part['id']}  {title}  [{', '.join(part['requirements'])}]")
        lines.append("    Files: " + ", ".join(part["implementation_files"] + part["test_files"]))
        if deletes := part.get("deletes") or part.get("delete_files"):
            lines.append("    Delete: " + ", ".join(deletes))
    limit = automatic_run.budget_for(None, None, planned=True, security_review=True, cfg=cfg)
    lines.extend([f"Up to {limit} model calls per part including earlier calls. Project approval rules apply.",
                  ("Local checks require a trusted project." if pending else LOCAL_NOTICE)
                  if attended else "Parts run in isolation.",
                  "The final project checks run with your account's permissions.",
                  f"Also run the committed acceptance program: {path}" if path else "No separate acceptance program.",
                  f"On success, create verrun/{branch or key} here. No switch, merge or push."])
    if resume or not branch or branch == key:
        lines.append(f"Request ID: {key}")
    prompt = "Continue the saved feature and run the final checks?" if resume else "Start this plan and run the final checks?"
    question = "\n".join(progress.printable(line) for line in lines) + f"\n{prompt}"
    if attended and pending:
        from . import local_checks
        first = next(part for part in parts if part["id"] == pending[0])
        return local_checks.confirm(ask, batch, pending, limit, question, minimum_proof(cfg, first, kind))
    require(automatic_run.confirm_run(ask, question + " [y/N] (Enter = No) "), "Declined. No feature work was started")
