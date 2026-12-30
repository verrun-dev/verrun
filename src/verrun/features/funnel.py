"""Route clearly large features through the composer without billing small requests for a size estimate."""
from pathlib import Path
import re
import shutil
import tempfile
import time

from .. import commit, model_call, openapi, progress, together
from ..cli import cli
from ..cli_commands import automatic_run
from ..cli_commands.request_input import checked
from ..core import (Blocked, assigned_role, now, profile, read_manifest, require, safe_path, selected, sha,
                    snapshot, tree_signature, write_json)
from ..feature_plan import OWNER_FILES
from ..log_safety import read_regular, redact_history
from ..metrics import engine_identity
from ..providers import Providers, effort_of, redact

MAX_CALLS = 3  # the initial composition plus at most two corrections, regardless of composer behaviour


_FILE = re.compile(r"(?<![\w.-])(?:[\w.-]+/)+[\w.-]+\.[a-zA-Z0-9]{1,12}(?![\w.-])")
_COUNT = re.compile(r"\b(\d{1,6})[ -]*(?:files?|filer(?:s)?)\b", re.I)
_MODULES = re.compile(
    r"\b(?:multi[- ]module|cross[- ]module|(?:multiple|several|all|across|flere|alle|tvers av)"
    r"(?:[ -]+(?:the|de|\d+|two|three|four|five|six|to|tre|fire|fem|seks|maven|gradle|jvm)){0,3}"
    r"[ -]+(?:modules|moduler|modulene)|"
    r"(?:add|create|introduce|opprett|lag|legg til)\s+(?:(?:a|en)\s+)?(?:new|ny)"
    r"(?:[ -]+(?:maven|gradle|jvm))?[ -]+(?:module|modul))\b", re.I)


def needs_plan(request):
    """Stay on the ordinary path unless the request explicitly spans modules or a large file set."""
    return (bool(_MODULES.search(request)) or any(int(n) > OWNER_FILES for n in _COUNT.findall(request))
            or len(set(_FILE.findall(request))) > OWNER_FILES)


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


def _call(root, cfg, local, provider, role, model, base, number, prompt, schema):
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
    with model_call.recorded_call(run_dir, record, work, model, time.monotonic(), lambda f: f.relative_to(root).as_posix()):
        _, payload, _ = model_call.answer(provider, role, model, prompt, work, contract, run_dir, record, signature)
        require(set(payload) == {"composition", "report"} and isinstance(payload["composition"], dict),
                "Expected a read-only feature proposal")
        return payload["composition"]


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


def try_run(root, cfg, local, args, typed, *, command, ask):
    """Return None for the existing single-task CLI, otherwise the managed runner's exit code."""
    path = getattr(args, "acceptance", None)
    if not (getattr(args, "compose", False) or path is not None or needs_plan(args.description)):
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
    if path is not None:
        together.usage(["F001"], checked(path))
        together.acceptance_files(root, cfg, path, base["commit"])
    provider = Providers(cfg, subscription=subscription, claude=claude)
    model_call.require_quota(local, model)
    prompt = (f"Plan this feature with {model['provider']}/{model['model']} on a read-only copy of the committed "
              f"workspace? Up to {MAX_CALLS} calls including corrections. No build or implementation yet. "
              "[y/N] (Enter = No) ")
    require(automatic_run.affirmative(ask(prompt)), "Declined. No model call was started")
    calls = 0

    def unchanged():
        require(_configuration(root) == settings and _source(root, cfg) == base,
                "Source or settings changed during planning. Review the changes and start the feature again")

    def propose(prompt_text, schema):
        nonlocal calls
        require(calls < MAX_CALLS, "Feature planning reached its model call limit. Review the request")
        unchanged()
        calls += 1
        return _call(root, cfg, local, provider, role, model, base, calls, prompt_text, schema)

    from . import composer
    result = composer.compose(root, cfg, request, ask=propose)
    unchanged()
    require(result.calls == calls, "Feature planning call count differs from the recorded calls")
    for assumption in getattr(result, "assumptions", ()):
        progress.say("  Proposed assumption: " + " ".join(checked(assumption).split()))
    if result.kind == "single":
        require(path is None, "The acceptance program requires a multi-part order. No task was started")
        progress.say("[VERRUN] This feature fits one task. Continuing with the original request.")
        return None
    require(result.kind == "plan", "Feature planning did not return a valid plan")
    from . import runner
    return runner.run(root, cfg, args, typed, result.document, command=command, ask=ask,
                      specs=_specifications(cfg, result))
