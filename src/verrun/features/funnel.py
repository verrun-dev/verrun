"""Route clearly large features through the composer without billing small requests for a size estimate."""
from pathlib import Path
import shutil
import tempfile
import time
from uuid import uuid4

from .. import commit, intake, model_call, openapi, progress
from ..cli import cli
from ..cli_commands import automatic_run
from ..cli_commands.request_input import checked
from ..core import (Blocked, assigned_role, now, profile, read_manifest, require, safe_path, selected, sha,
                    snapshot, tree_signature, write_json)
from ..feature_plan import OWNER_FILES
from ..log_safety import read_regular, redact_history
from ..metrics import engine_identity
from ..policy import approval_points
from ..policy.verification_choice import VerificationConflict
from ..policy.workflow_choice import resolve
from ..providers import Providers, effort_of, redact
from . import acceptance
from .feature_routing import keeps_order, milestone_order, needs_plan, requests_preserve

MAX_CALLS = 3  # the initial composition plus at most two corrections, regardless of composer behaviour


def _options(args):
    unsupported = ("max_calls", "ask_at", "check", "no_check", "describe", "depends_on", "requires_source",
                   "priority", "json", "plan", "prepare", "draft_plan", "resume")
    flags = ["--" + key.replace("_", "-") for key in unsupported if getattr(args, key, None)]
    if getattr(args, "interactive", None) is False:
        flags.append("--non-interactive")
    require(not flags, "Multi-part features use an interactive plan and per-part budgets. Remove " + ", ".join(flags))
    require(args.kind in ("feature", "refactor"), "Use feature or refactor for a multi-part request")


def _source(root, cfg):
    """Exactly the committed workspace a private clone receives. An untracked SPEC.md stays input only."""
    head = commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True)
    require(not commit.text(root, "status", "--porcelain", "--untracked-files=no", local_only=True),
            "Commit or set aside tracked changes before composing a private feature")
    require(commit.git(root, "--no-literal-pathspecs", "check-ignore", "-q", ".verrun/local/features/",
                       check=False, local_only=True).returncode == 0, "The project must ignore .verrun/local/")
    tree = commit.tree(root, head, local_only=True)
    require(not any(p.casefold().startswith(".verrun/local/") or p.casefold() == ".verrun/verrun.local.toml"
                    for p in tree), "The starting commit includes private settings or task state")
    ignore = " and the ignore rules in .verrun/.gitignore" if (root / ".verrun/.gitignore").is_file() else ""
    require(".verrun/verrun.toml" in tree,
            f"A private feature needs committed project settings. Review and commit .verrun/verrun.toml{ignore} "
            "first. Keep verrun.local.toml private.")
    names = [p for p in tree if selected(cfg, p)]
    fingerprint, manifest = read_manifest(root, names)
    require(not commit.manifest_differences(root, tree, manifest, local_only=True),
            "The workspace differs from the commit. Restore the committed source before composing a feature")
    return {"commit": head, "fingerprint": fingerprint, "manifest": manifest}


def _configuration(root):
    return tuple(sha(read_regular(path)) if path.exists() else None for path in (
        safe_path(root, ".verrun/verrun.toml"), safe_path(root, ".verrun/verrun.local.toml")))


def _envelope(schema):
    """model_call.answer requires a report. Keep the composer's response contract intact inside it."""
    envelope = {"type": "object", "additionalProperties": False, "required": ["report", "composition"],
                "properties": {"report": {"type": "string"}, "composition": schema}}
    if "$defs" in schema:
        envelope["$defs"] = schema["$defs"]
    return envelope


def _call(root, cfg, local, provider, role, model, base, number, *, prompt, schema, args):
    model_call.require_quota(local, model)
    provider.ready(model, root)
    text = "".join(c for c in prompt if c.isprintable() or c in "\n\t\u00a0\u202f")
    prompt = (redact(redact_history(text)) + "\n\nReturn the requested object inside composition, with one "
              "short summary in report. Do not write files.")
    home = safe_path(local, "features")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="compose-", dir=home))
    contract, work = run_dir / "schema.json", run_dir / "snapshot"
    try:
        write_json(contract, _envelope(schema))
        snapshot(root, work, base)
        openapi.mask_snapshot(work, cfg, base["manifest"])
        signature = tree_signature(work)
    except BaseException:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    progress.say(f"[MODEL] Feature composition · {model['provider']}/{model['model']} · {number}/{MAX_CALLS}")
    record = {"stage": "compose", "role": role, "slot": role, "provider": model["provider"],
              "requested_model": model["model"], "effort": effort_of(model), "started_at": now(),
              "artifact_directory": run_dir.relative_to(root).as_posix(), "prompt_bytes": len(prompt.encode()),
              "engine": engine_identity(), "baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"]}
    record["feature_id"] = args.feature_id
    try:
        with model_call.recorded_call(run_dir, record, work, model, time.monotonic(), lambda f: f.relative_to(root).as_posix()):
            _, payload, _ = model_call.answer(provider, role, model, prompt, work, contract, run_dir, record, signature)
            require(set(payload) == {"composition", "report"} and isinstance(payload["composition"], dict),
                    "Expected a read-only feature proposal")
            return payload["composition"]
    finally:
        from .journal import call
        args.composition_runs.append(call(record))


def _size(root, cfg, parts):
    """Count the effective writer set, including the same automatic note as the plan preview."""
    files = sorted({path for part in parts for path in part["implementation_files"]})
    tests = {path for part in parts for path in part["test_files"]}
    return len(intake.with_changelog(root, cfg, files)) + len(tests)


def _specifications(cfg, result):
    """Only pair complete composer output with its own files. Refinement rechecks it against each actual base."""
    specs = {}
    for part in result.document["parts"]:
        key = part["id"]
        report = result.specs.get(key)
        meta = result.details.get(key)
        if not isinstance(report, str) or not isinstance(meta, dict) or meta.get("title") != part["title"]:
            continue
        if report != part.get("description") or not report.startswith(f"# {key}: "):
            continue
        if "risk" not in meta or meta.get("verification") not in ("green", "preserve"):
            continue
        detail = {"outcome": "ready", "title": meta["title"], "risk": meta["risk"],
                  "pipeline": cfg["default_pipeline"], "verification": meta["verification"], "red_suite": None,
                  "paths": [], "findings": [], "test_files": part["test_files"],
                  "implementation_files": part["implementation_files"]}
        if part.get("deletes"):
            detail["delete_files"] = part["deletes"]
        specs[key] = {"report": report.replace(f"# {key}: ", f"# {key} ", 1), "refinement": detail}
    return specs


def _proof(cfg, kind, request=""):
    """What the planner must know about the project's proof. A certain conflict stops before consent and any call."""
    try:
        mode = resolve(cfg, kind, preserve=requests_preserve(kind, request)).verification
    except VerificationConflict as error:
        raise VerificationConflict(f"{error} No model call was started.") from error
    return {"preserve": "The project requires preserve verification. In every part, new tests use only declarations "
                        "that exist before that part and pass both before and after it. Never change existing tests.\n",
            "red": "The project requires RED verification. Every part needs a test file with a test that fails on "
                   "the code before that part, through a declaration that already exists. Never invent a failure.\n",
            }.get(mode, "")


def needs_composition(args):
    return (getattr(args, "compose", False) or getattr(args, "acceptance", None) is not None
            or needs_plan(args.description) or requests_preserve(getattr(args, "kind", None), args.description))


def try_run(root, cfg, local, args, typed, *, command, ask):
    """Return None for the existing single-task CLI, otherwise the managed runner's exit code."""
    path = getattr(args, "acceptance", None)
    proof = _proof(cfg, args.kind, args.description)
    if not needs_composition(args):
        return None
    _options(args)
    request = checked(args.description)
    require(ask is not None, "Use an interactive terminal to confirm feature planning and project checks")
    role = assigned_role(cfg, cfg["default_pipeline"], "refiner")
    model = profile(cfg, role)
    subscription, claude = automatic_run.permissions(cfg, args)
    require(subscription or model["provider"] == "local", automatic_run.SUBSCRIPTION_REASON + f" Run {cli()} setup")
    require(claude or model["provider"] != "claude", automatic_run.claude_reason([role]) + f" Run {cli()} setup")
    base, settings = _source(root, cfg), _configuration(root)
    path = acceptance.selected(cfg, args)
    if path is not None:
        acceptance.lock(root, cfg, path, base["commit"])
    provider = Providers(cfg, subscription=subscription, claude=claude)
    model_call.require_quota(local, model)
    milestones, links = milestone_order(request)
    intention = "refactoring" if args.kind == "refactor" else "feature"
    prompt = (f"Plan this {intention} with {model['provider']}/{model['model']} on a read-only copy of the committed "
              f"workspace? Up to {MAX_CALLS} calls including corrections. No build or implementation yet. "
              "[y/N] (Enter = No) ")
    from .confirmation import LOCAL_NOTICE, attended_runner
    if attended_runner(cfg, args):
        prompt = LOCAL_NOTICE + "\n" + prompt
    elif milestones or path is not None:
        # An optional split may still become a single task without a private build.
        from ..verification import isolated_java
        from .. import verification_coverage
        if (isolated_java.preflight_private(root, cfg["quality"]) and
                "Testcontainers dependency" in verification_coverage.repository(root, base["manifest"]).signals):
            prompt = ("Testcontainers detected. Isolated checks cannot access the host Docker socket. "
                      f"If your tests need it, decline and review {isolated_java.VARIABLE} before planning.\n" + prompt)
    if requests_preserve(args.kind, request):
        prompt = "PRESERVE required for every part. Tests must pass before and after the change.\n" + prompt
    if getattr(args, "feature_name", None) or request.lstrip().startswith("#"):
        from . import names
        prompt = f"Request · {names.title(args, intention)}\n" + prompt
    require(automatic_run.confirm_run(ask, prompt), "Declined. No model call was started")
    args.feature_id = "feature-" + uuid4().hex[:12]
    args.composition_runs = []
    calls = 0

    def unchanged():
        require(_configuration(root) == settings and _source(root, cfg) == base,
                "Source or settings changed during planning. Review the changes and start the feature again")

    def propose(prompt_text, schema):
        nonlocal calls
        require(calls < MAX_CALLS, "Feature planning reached its model call limit. Review the request")
        unchanged()
        calls += 1
        if args.kind == "refactor":
            prompt_text = ("This is a refactoring. Keep public behavior and compatibility unless the request "
                           "explicitly changes them. Require regression evidence for each part.\n" + prompt_text)
        prompt_text = proof + prompt_text
        if milestones:
            prompt_text = (f"Keep all {milestones} numbered milestones separate, even in a small request. "
                           "Include their dependencies in depends_on.\n" + prompt_text)
        return _call(root, cfg, local, provider, role, model, base, calls,
                     prompt=prompt_text, schema=schema, args=args)

    from . import composer
    limit = approval_points.limit(cfg, OWNER_FILES)

    def check(root, cfg, document, tree):
        planned = composer._standard_check(root, cfg, document, tree)
        if milestones:
            require(keeps_order(planned["parts"], milestones, links),
                    f"Keep all {milestones} numbered milestones separate with their dependencies in depends_on",
                    code="milestone_order")
        # Use the composer's bounded correction loop before creating the clone. A final valid but
        # indivisible part still goes to the ordinary owner gate. Never weaken a manual policy.
        # A production file, test and automatic note must be able to fit together.
        if calls < MAX_CALLS and limit >= 3 and not approval_points.required(cfg, "baseline"):
            for part in planned["parts"]:
                count = _size(root, cfg, [part])
                require(count <= limit,
                        f"{part['id']} would need owner review for {count} files. Split into buildable parts of "
                        f"at most {limit} files including tests and any automatic {intake.CHANGELOG}. "
                        "Keep every requested change and its evidence.")
        return planned

    def managed(parts):
        return path is not None or (len(parts) > 1 and (milestones > 0 or _size(root, cfg, parts) > limit))

    result = composer.compose(root, cfg, request, ask=propose, check=check, kind=args.kind, managed=managed)
    unchanged()
    require(result.calls == calls, "Feature planning call count differs from the recorded calls")
    require(result.kind in ("plan", "single"), "Feature planning did not return a valid plan")
    for assumption in getattr(result, "assumptions", ()):
        progress.say("  Proposed assumption: " + " ".join(checked(assumption).split()))
    # The composer counts explicit files. An implicit note or a smaller project limit can make a
    # corrected split essential even when the combined explicit paths fit its single-task threshold.
    parts = result.document["parts"]
    if result.kind == "single" and not managed(parts):
        progress.say("[VERRUN] This feature fits one task. Continuing with the original request.")
        return None
    from . import runner
    specs = _specifications(cfg, result)
    if requests_preserve(args.kind, request):
        require(all(specs.get(p["id"], {}).get("refinement", {}).get("verification") == "preserve"
                    for p in parts), "Every part needs a complete PRESERVE specification before starting.")
    return runner.run(root, cfg, args, typed, result.document, command=command, ask=ask, specs=specs)
