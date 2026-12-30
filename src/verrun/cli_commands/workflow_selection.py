"""Choose the steps for this checkout without changing verification or approval settings."""
from .. import onboarding
from ..cli import cli
from ..core import Blocked, load_config, require, safe_path
from ..log_safety import diagnostic_line
from ..policy.workflow_choice import resolve


def _save(root, shared, value):
    local = safe_path(root, onboarding.LOCAL_FILE)
    shared_before = shared.read_bytes()
    before = local.read_text() if local.is_file() else None
    current = before if before is not None else "\n".join(onboarding.LOCAL_HEADER) + "\n"
    name = None if value == "auto" else value
    text = onboarding.with_setting(current, "verrun", "preferred_pipeline", name)
    if name is not None:
        cfg = onboarding.validated(root, text)
        resolve(cfg, "feature", pipeline=name, risk="low")
    if text == current:
        return False
    onboarding.save_local(root, before, text, shared_before=shared_before)
    return True


def run(root, words, out=print):
    usage = f"{cli()} config workflow [auto|NAME]"
    require(len(words) <= 1 and (not words or words[0].isprintable()), usage)
    shared = safe_path(root, ".verrun/verrun.toml")
    if words and _save(root, shared, words[0]):
        out(f"Saved in {onboarding.LOCAL_FILE}. Already selected task pipelines stay pinned.")
    cfg = load_config(shared)
    selected = cfg["verrun"].get("preferred_pipeline", "auto")
    out(f"Workflow  {diagnostic_line(selected)} · this checkout")
    if selected != "auto":
        effective = resolve(cfg, "feature", risk="low").pipeline
        if effective != selected:
            out(f"  Project requirements take precedence. Using {diagnostic_line(effective)} for routine features.")
    out("  auto  follow the refiner and project rules")
    for name, pipeline in cfg["pipelines"].items():
        label = diagnostic_line(name)
        try:
            choice = resolve(cfg, "feature", pipeline=name, risk="low")
        except Blocked as error:
            out(f"  {label}  unavailable · {diagnostic_line(str(error))}")
            continue
        plan = "reviewed plan" if choice.planned else "no plan for low risk"
        review = pipeline.get("independence", "provider")
        out(f"  {label}  {plan} · independent {review} review")
    out("Minimum proof and scheduled approvals with automatic execution")
    for kind in ("feature", "refactor"):
        try:
            choice = resolve(cfg, kind)
        except Blocked as error:
            out(f"  {kind}  {diagnostic_line(str(error))}")
            continue
        points = ", ".join(choice.approvals) or "none scheduled"
        out(f"  {kind}  {choice.verification.upper()} · {points}")
    out("Risk, changed tests or team rules can require a plan and extra approvals.")
    out(f"Choose once with {usage}. See team requirements with {cli()} config profile.")
    return 0
