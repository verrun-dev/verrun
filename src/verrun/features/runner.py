"""Run one approved feature in a private clone and return its verified tip to a new local branch."""
from pathlib import Path
import shlex
from uuid import uuid4

from .. import commit, intake, progress
from ..cli import LOCAL, cli
from ..cli_commands import automatic_run, feature
from ..cli_commands.batch_integrate import Integration
from ..core import load_config, require, safe_path
from . import acceptance, private


def _confirm(ask, cfg, key, parts, path, *, files=(), resume=False):
    require(ask is not None, "Run this feature in an interactive terminal to confirm the plan and final build")
    lines = [f"{key} · {len(parts)} {'part' if len(parts) == 1 else 'parts'} · --auto in a private clone"]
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
                  "Parts run in isolation. The final project checks run with your account's permissions.",
                  f"Also run the committed acceptance program: {path}" if path else "No separate acceptance program.",
                  f"On success, create verrun/{key} here. No switch, merge or push."])
    prompt = "Continue the saved feature and run the final checks?" if resume else "Start this plan and run the final checks?"
    question = "\n".join(progress.printable(line) for line in lines) + f"\n{prompt} [y/N] (Enter = No) "
    require(automatic_run.affirmative(ask(question)), "Declined. No feature work was started")


def _prepare(root, cfg, args, document, specs, ask, key):
    start = commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True)
    doc, plan, files = feature.preview(root, cfg, document, start)
    kind = getattr(args, "kind", None) or "feature"
    require(kind in ("feature", "refactor") and (kind == "refactor" or not any(p.get("deletes") for p in plan["parts"])),
            "Use --kind refactor for a plan that deletes files")
    path = acceptance.selected(cfg, args)
    locked = feature.lock_acceptance(root, cfg, plan, path, start) if path is not None else None
    _confirm(ask, cfg, key, plan["parts"], path, files=files)
    private.check_source(root, {"start": start, "settings": private.settings(cfg)})
    target = private.location(root, key, create=True)
    branch, shared = feature.private_clone(root, cfg, target, start)
    active = private.carry_choices(target, cfg, shared)
    base = start
    if files:
        from . import scaffold
        base = scaffold.prepare(target, plan["scaffold"])
        active = load_config(target / ".verrun/verrun.toml")
    validated = feature.validate(target, active, doc, base)
    require(validated == {k: v for k, v in plan.items() if k != "scaffold"},
            "The committed project does not match the proposed scope")
    result = feature.register(root, target, active, validated, base, branch, kind, path, locked,
                              managed=True, specs=specs)
    return target, private.save(root, target, start, result["pin"], cfg)


def _integration(target, pin):
    cfg = load_config(safe_path(target, ".verrun/verrun.toml"))
    intake.load_tasks(target, cfg)
    return Integration(target, safe_path(target, ".verrun/local"), cfg, pin)


def _finish(root, target, key, record, command):
    pin = record["pin"]
    batch = _integration(target, pin)
    before = batch.preview()
    require(not before["remaining"], "The feature still has parts to integrate")
    progress.say("[VERRUN] Checking all deliveries together and building the integrated project")
    status = command(["check", "--integrated", pin], target)
    if status:
        return status
    require(batch.preview() == before, "The verified delivery changed before it could be returned")
    private.publish(root, target, record, key, before["base"])
    return 0


def run(root, cfg, args, typed, document, *, command, ask, specs=None):
    """Only explicit terminal permission covers the local build. Re-read project permissions on every resume."""
    require(not getattr(args, "max_calls", None), "A multi-part feature has a separate call budget per task")
    require(not getattr(args, "ask_at", None), "Use project approvals for a multi-part feature")
    resume = getattr(args, "resume", None)
    if resume is not None:
        require(document is None and getattr(args, "acceptance", None) is None,
                "The saved feature already identifies its plan and any acceptance check")
        if resume is True:
            keys = private.unfinished(root)
            require(keys, "No unfinished feature in this checkout. Start one from a description or SPEC.md")
            require(len(keys) == 1, "Choose the feature to continue:\n" +
                    "\n".join(f"  {cli()} feature --resume {item}" for item in keys))
            resume = keys[0]
        key = resume
        target = private.location(root, key)
        record = private.restore(root, target, cfg)
        private.check_source(root, record)
        batch = _integration(target, record["pin"])
        batch.preview()
        _confirm(ask, batch.cfg, key, batch.parts, batch.plan["acceptance"], resume=True)
    else:
        require(isinstance(document, dict), "Expected a feature plan")
        key = "feature-" + uuid4().hex[:12]
        target, record = _prepare(root, cfg, args, document, specs, ask, key)

    # Never echo a description, credentials, approval switches or the private order's full pin in task history.
    again = f"{cli()} feature --resume {key}"
    flags = [flag for flag, granted in zip(("--subscription-only", "--authorize-claude"),
                                          automatic_run.permissions(cfg, args)) if granted]
    progress.say(f"[VERRUN] Private clone ready · resume from this checkout with {again}")
    returned = False
    try:
        private.check_source(root, record)
        code = command(["run-all", "--isolated", "--integrate", record["pin"], *flags], target, typed=again)
        if code:
            return code
        code = _finish(root, target, key, record, command)
        if code:
            return code
        returned = True
        progress.say(f"[VERRUN] Verified branch verrun/{key} · your checkout is unchanged")
        progress.say(f"  git diff HEAD...verrun/{key}")
        return 0
    finally:
        if not returned:
            # A relative launcher in the clone would run the feature's modified copy of Verrun.
            launcher = shlex.quote(str(Path.cwd() / "verrun")) if cli() == LOCAL else cli()
            progress.say(f"Private work saved. Inspect the clone: (cd {shlex.quote(str(target))} && {launcher} status)")
            progress.say(f"After resolving the stop, continue from the original checkout: {again}")
