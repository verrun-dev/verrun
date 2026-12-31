"""Run one approved feature in a private clone and return its verified tip to a new local branch."""
from pathlib import Path
import shlex
from uuid import uuid4

from .. import __version__, commit, intake, progress
from ..cli import LOCAL, cli
from ..cli_commands import automatic_run, feature
from ..cli_commands.batch_integrate import Integration
from ..core import Blocked, load_config, require, safe_path
from . import acceptance, journal, names, private, receipts, resume as recovery
from .confirmation import attended_runner, confirm


def _prepare(root, cfg, args, document, specs, ask, key, *, attended=False):
    start = commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True)
    doc, plan, files = feature.preview(root, cfg, document, start)
    kind = getattr(args, "kind", None) or "feature"
    require(kind in ("feature", "refactor") and (kind == "refactor" or not any(p.get("deletes") for p in plan["parts"])),
            "Use --kind refactor for a plan that deletes files")
    path = acceptance.selected(cfg, args)
    locked = feature.lock_acceptance(root, cfg, plan, path, start) if path is not None else None
    label = names.title(args, plan["parts"][0]["title"])
    slug = names.choose(root, key, label)
    # A private registration runs no project code. Save it before asking for local
    # builds so a decline costs no new composition. Scaffolding itself needs consent.
    defer = attended and not files
    if not defer:
        preview = [{**part, "specification": (specs or {}).get(part["id"])} for part in plan["parts"]]
        confirm(ask, cfg, key, preview, path, kind=kind, files=files, title=label, branch=slug,
                attended=attended)
    private.check_source(root, {"start": start, "engine": __version__, "settings": private.settings(cfg)})
    target = private.location(root, key, create=True)
    branch, shared = feature.private_clone(root, cfg, target, start)
    active = private.carry_choices(target, cfg, shared)
    from .. import experience, lesson_review
    if lesson_review.enabled(cfg):
        experience.carry(root, target)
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
    return target, private.save(root, target, start, result["pin"], cfg, slug=slug, title=label), defer


def _integration(target, pin):
    cfg = load_config(safe_path(target, ".verrun/verrun.toml"))
    intake.load_tasks(target, cfg)
    return Integration(target, safe_path(target, ".verrun/local"), cfg, pin)


def _finish(root, target, key, record, command, log):
    pin = record["pin"]
    batch = _integration(target, pin)
    before = batch.preview()
    require(not before["remaining"], "The feature still has parts to integrate")
    progress.say("[VERRUN] Checking all deliveries together and building the integrated project")
    status = command(["check", "--integrated", pin], target)
    if status:
        return status
    require(batch.preview() == before, "The verified delivery changed before it could be returned")
    item = log.update("RETURNING", before["applied"]) if log else None
    private.publish(root, target, record, key, before["base"])
    if log:
        log.delivered(item)
    return 0


def run(root, cfg, args, typed, document, *, command, ask, specs=None):
    """Only explicit terminal permission covers the local build. Re-read project permissions on every resume."""
    require(not getattr(args, "max_calls", None), "A multi-part feature has a separate call budget per task")
    require(not getattr(args, "ask_at", None), "Use project approvals for a multi-part feature")
    resume = getattr(args, "resume", None)
    defer = False
    checks = snapshot = None
    if resume is not None:
        require(document is None and getattr(args, "acceptance", None) is None,
                "The saved feature already identifies its plan and any acceptance check")
        if resume is True:
            keys = private.unfinished(root)
            require(keys, "No unfinished feature in this checkout. Start one from a description or SPEC.md")
            if len(keys) > 1:
                refs = names.branch_refs(receipts.records(root / ".verrun/local"))
                raise Blocked("Choose the feature to continue:\n" +
                              "\n".join(f"  {cli()} feature --resume {refs.get(item, item)}" for item in keys))
            resume = keys[0]
        local = safe_path(root, ".verrun/local")
        key = names.resolve(local, resume)
        target = private.location(root, key)
        record = private.restore(root, target, cfg)
        private.check_source(root, record)
        batch = _integration(target, record["pin"])
        require(not commit.text(root, "rev-parse", "--verify", "--quiet", "refs/heads/verrun/" + private.destination(record, key),
                                check=False, local_only=True), "A result branch already exists. Inspect it before resuming.")
        attended = attended_runner(batch.cfg, args, target) if batch.plan["version"] == 2 else None
    else:
        require(isinstance(document, dict), "Expected a feature plan")
        key = getattr(args, "feature_id", None) or "feature-" + uuid4().hex[:12]
        attended = attended_runner(cfg, args)
        target, record, defer = _prepare(root, cfg, args, document, specs, ask, key, attended=bool(attended))
        if defer:
            batch = _integration(target, record["pin"])

    if resume is not None or defer:
        started = private.starting_release(record, cfg)
        snapshot = recovery.preview(batch, key, started)
        pending = tuple(k for k in snapshot["remaining"] if snapshot["stages"][k] != "COMPLETED")
        checks = confirm(ask, batch.cfg, key, batch.parts, batch.plan["acceptance"],
                         resume=bool(resume), checkpoint=recovery.summary(snapshot, started) if resume else None,
                         attended=bool(attended), batch=batch, pending=pending,
                         branch=private.destination(record, key),
                         title=names.resume_title(local, key, record) if resume else record["title"])

    with private.delivery_lock(target):
        # Consent belongs to this invocation. A change while the prompt was open
        # must not resurrect a revoked permission or dispatch a different order.
        cfg = load_config(root / ".verrun/verrun.toml")
        require(private.restore(root, target, cfg) == record, "The saved feature changed during confirmation")
        if snapshot is not None:
            current = _integration(target, record["pin"])
            require(recovery.preview(current, key, started) == snapshot,
                    "Feature progress changed during confirmation. Review it again before continuing.")
        for ref in {key, private.destination(record, key)}:
            require(not commit.text(root, "rev-parse", "--verify", "--quiet", "refs/heads/verrun/" + ref,
                                    check=False, local_only=True), "A result branch already exists. Inspect it before resuming.")
        if resume and (checks is None or checks.first is not None) and (missing := snapshot.get("uncommitted")):
            # Reuse the normal locked commit command and its separate terminal confirmation.
            code = command(["commit", missing[0]], target, chained=True)
            if code:
                refs = names.branch_refs(receipts.records(local), cfg["tasks"].values())
                progress.say(f"Private work saved. Continue from this checkout: {cli()} feature --resume {refs.get(key, key)}")
                return code
            private.check_source(root, record)
            cfg = load_config(root / ".verrun/verrun.toml")
            require(private.restore(root, target, cfg) == record,
                    "The saved feature changed during commit confirmation")
            require(recovery.preview(_integration(target, record["pin"]), key, started)
                    == {k: v for k, v in snapshot.items() if k != "uncommitted"},
                    "Feature progress changed during commit confirmation. Review it again before continuing.")
        return _deliver(root, cfg, args, target, record, key, resume, command,
                        snapshot.get("checkpoint") if resume else None, attended, checks)


def _deliver(root, cfg, args, target, record, key, resume, command, checkpoint=None, attended=None, checks=None):
    # Never echo a description, credentials, approval switches or the private order's full pin in task history.
    again = f"{cli()} feature --resume {key}"
    flags = [flag for flag, granted in zip(("--subscription-only", "--authorize-claude"),
                                          automatic_run.permissions(cfg, args)) if granted]
    log = None
    try:
        require(commit.git(root, "--no-literal-pathspecs", "check-ignore", "-q", ".verrun/local/features/",
                           check=False, local_only=True).returncode == 0, "The project must ignore .verrun/local/")
        log = journal.Journal(root, key, record, _integration(target, record["pin"]), args, resume)
    except receipts.ERRORS:
        progress.say("[VERRUN] Local feature report unavailable. The private order is unchanged.")
    returned = False
    stopped_by_owner = False
    try:
        private.check_source(root, record)
        with journal.observing(log):
            ref = _reference(log, cfg, key)
            progress.say(f"[VERRUN] Private clone ready · verrun/{private.destination(record, key)}")
            progress.say(f"Resume from this checkout with {cli()} feature --resume {ref}")
            if attended:
                batch = _integration(target, record["pin"])
                require(attended_runner(batch.cfg, args, target) is attended,
                        "The build mode changed during confirmation. Review the saved plan again.")
                if checks is not None and checks.first is None:
                    stopped_by_owner = True
                    progress.say(f"[VERRUN] Build permission was not granted. Plan saved. Continue with {again}")
                    return 130 if checks.interrupted else attended.stopped
                code = attended.attended_parts(batch, again, flags, checkpoint, checks=checks)
            else:
                options = {"typed": again}
                if checkpoint:
                    options["carried"] = automatic_run.AutomaticRun(again)
                    options["carried"].feature_checkpoint = checkpoint
                code = command(["run-all", "--isolated", "--integrate", record["pin"], *flags], target, **options)
        if code:
            stopped_by_owner = code == 130
            return code
        code = _finish(root, target, key, record, command, log)
        if code:
            return code
        returned = True
        branch = private.destination(record, key)
        progress.say(f"[VERRUN] Verified branch verrun/{branch} · your checkout is unchanged")
        progress.say(f"  git diff HEAD...verrun/{branch}")
        if log:
            progress.say(f"  {cli()} report {_reference(log, cfg, key)}")
        return 0
    finally:
        if not returned:
            if log:
                log.update("PAUSED", log.applied)
                ref = _reference(log, cfg, key)
                progress.say(f"[VERRUN] {log.meta['title']} · {len(log.applied)}/{len(log.batch.parts)} parts integrated · "
                             f"{cli()} status {ref}")
                again = f"{cli()} feature --resume {ref}"
            if stopped_by_owner:
                progress.say(f"Private work saved. Continue from this checkout: {again}")
            else:
                # A relative launcher in the clone would run the feature's modified copy of Verrun.
                launcher = shlex.quote(str(Path.cwd() / "verrun")) if cli() == LOCAL else cli()
                progress.say(f"Private work saved. Inspect the clone: (cd {shlex.quote(str(target))} && {launcher} status)")
                progress.say(f"After resolving the stop, continue from the original checkout: {again}")


def _reference(log, cfg, key):
    """The ID always works, even when a receipt could not be saved or has a conflicting alias."""
    if log:
        try:
            refs = names.branch_refs(receipts.records(log.local), cfg["tasks"].values())
            if refs.get(key) == "verrun/" + log.meta.get("slug", ""):
                return refs[key]
        except receipts.ERRORS:
            pass
    return key
