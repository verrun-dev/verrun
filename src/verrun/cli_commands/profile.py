"""Show the effective workflow and select a checkout profile using the normal config validator."""
import re
import tomllib

from .. import intake, onboarding
from ..cli import cli
from ..core import Blocked, load_config, require, safe_path, selected
from ..log_safety import diagnostic_line
from ..policy import approval_points, strictness


def _setting(text, choice):
    original = tomllib.loads(text)
    table = original.get("strictness", {})
    require(isinstance(table, dict) and not set(table).difference({"profile"}),
            f"Custom settings found. Edit [strictness] in {onboarding.LOCAL_FILE} to keep or remove them.")
    if choice != "team":
        return onboarding.with_setting(text, "strictness", "profile", choice)
    if "strictness" not in original:
        return text

    # An empty table selects standard. Remove its header too, checking any lookalike inside a string.
    del original["strictness"]
    lines = onboarding.with_setting(text, "strictness", "profile", None).split("\n")
    for index, line in enumerate(lines):
        if match := re.fullmatch(r"\s*\[\s*strictness\s*\]\s*(#.*)?", line):
            kept = [match[1]] if match[1] else []
            proposed = "\n".join([*lines[:index], *kept, *lines[index + 1:]])
            try:
                if tomllib.loads(proposed) == original:
                    return proposed
            except tomllib.TOMLDecodeError:
                pass
    raise Blocked(f"Cannot safely remove [strictness]. Remove that table in {onboarding.LOCAL_FILE}.")


def _points(cfg):
    points = approval_points.required_points(cfg)
    result = ", ".join(points) or "none scheduled"
    if "plan" not in points and approval_points.required(cfg, "plan"):
        result += " (+ plan if created)"
    return result


def _checks(policy):
    return (f"{policy.verification.upper()} · {policy.review} review"
            + (" · changelog required" if policy.require_changelog else ""))


def _options(cfg, shared, out):
    for name, gates in strictness.PROFILES.items():
        try:
            table = approval_points.with_local(shared.get("strictness"), {"profile": name})
            proposed = {**cfg, "strictness": table}
            approval_points.validate(proposed)
        except Blocked as error:
            out(f"  {name:10} unavailable · {error}")
        else:
            out(f"  {name:10} {_points(proposed)} · {_checks(gates)}")
    out("  team       restore project settings. Team requirements always apply.")


def _summary(cfg, personal, out):
    policy = approval_points.gates(cfg)
    name = policy.profile if policy else "project defaults"
    if policy and policy.overrides:
        name += f" (based on {policy.base})"
    out(f"Profile  {name} · {'this checkout' if personal else 'team'}")
    out(f"Approvals with --auto  {_points(cfg)}")
    if policy:
        out(f"Minimum checks  {_checks(policy)}")
        if policy.require_changelog and not (selected(cfg, intake.CHANGELOG)
                                             and cfg["file_rules"].writable_documentation(intake.CHANGELOG)):
            out(f"Before starting a task, allow {intake.CHANGELOG} in both [workspace] and [classification].")
    pipelines = [diagnostic_line(name) for name, p in cfg["pipelines"].items() if approval_points.eligible(cfg, p)]
    out(f"Compatible pipelines  {', '.join(pipelines)}")
    example = next((name for name in pipelines if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name)), "NAME")
    out(f"Let Verrun choose by risk or use {cli()} refine ID --pipeline {example}.")
    out("Build permission, risk checks and call limits still apply.")


def run(root, words, out=print):
    choices = (*strictness.PROFILES, "team")
    usage = f"{cli()} config profile " + "|".join(choices)
    require(not words or len(words) == 1 and words[0] in choices, usage)
    shared = safe_path(root, ".verrun/verrun.toml")
    local = safe_path(root, onboarding.LOCAL_FILE)
    shared_before = shared.read_bytes()
    before = local.read_text() if local.is_file() else None
    current = before if before is not None else "\n".join(onboarding.LOCAL_HEADER) + "\n"
    text = _setting(current, words[0]) if words else current
    if text != current:
        # Validate the proposed settings, even when the old profile conflicts with a new team minimum.
        onboarding.save_local(root, before, text, shared_before=shared_before)
        out(f"Saved in {onboarding.LOCAL_FILE}. Open tasks may need fresh approval.")
    cfg = load_config(shared)
    personal = tomllib.loads(text)
    _summary(cfg, "strictness" in personal, out)
    if not words:
        if set(personal.get("strictness", {})).difference({"profile"}):
            out(f"Edit your custom [strictness] settings in {onboarding.LOCAL_FILE}.")
        else:
            out(f"\nChoose for this checkout with {usage}")
            _options(cfg, tomllib.loads(shared_before.decode()), out)
    return 0
