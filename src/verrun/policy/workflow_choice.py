"""Which steps, proof and approvals a task gets under the project's policy. Pure: no files, models or task state.

    resolve(cfg, kind, risk="normal") -> Choice(pipeline="standard", verification="green", approvals=(), planned=True)

An unknown fact (risk None, before refinement) decides nothing, so call again once the refinement is known.
A combination that cannot be approved raises Blocked. An explicit pipeline is never replaced. This gives the
decision, not the authority: refinement and every approval still check the actual scope themselves.
"""
from dataclasses import dataclass

from . import approval_points
from ..kernel.errors import Blocked, require
from .verification_choice import VerificationConflict, choose

KINDS = ("feature", "bug", "improvement", "security", "refactor", "docs")
RISKS = ("low", "normal", "security", "deep")


@dataclass(frozen=True)
class Choice:
    pipeline: str       # a name in [pipelines]
    verification: str   # the least accepted proof: "green", "preserve" or "red"
    approvals: tuple    # what the owner always approves. Scope size, changed tests and deep risk can add to it
    planned: bool       # whether the pipeline has a plan stage


def _verification(cfg, kind, deletes, test_updates, preserve):
    if preserve and (kind != "refactor" or test_updates):
        raise VerificationConflict("PRESERVE needs a refactoring with unchanged existing tests.")
    if deletes and test_updates:
        raise VerificationConflict(
            "One task cannot both delete source files and change existing test lines. "
            "Do the deletion and the changed tests in separate tasks.")
    mode = choose(cfg, kind, deletes=deletes, preserve=preserve)
    # Preserve compares unchanged tests. Above GREEN, changed test lines therefore have to show RED.
    return "red" if mode == "preserve" and test_updates else mode


def _plan_reason(cfg, kind, risk, deletes, test_updates, ask_at):
    """Why this task needs a plan stage, or None. The first reason is the one the owner can do least about."""
    policy = approval_points.gates(cfg)
    if policy and policy.plan_required():
        return "Project policy requires a plan"
    if "plan" in approval_points.required_points(cfg):
        return "The [verrun] ask_at setting asks for approval of a plan"
    if kind == "security" and risk != "deep":
        return "A security task needs a reviewed plan"
    if risk not in (None, "low"):
        return f"A task of risk {risk} needs a reviewed plan"
    if deletes:
        return "Deleting source files needs a reviewed plan"
    if test_updates:
        return "Changing existing test lines needs a reviewed plan"
    return "--ask-at plan asks for approval of a plan" if "plan" in ask_at else None


def _pipeline(cfg, wanted, reason):
    pipelines = cfg["pipelines"]

    def planned(name):
        return pipelines[name].get("plan", True)

    def lawful(name):
        return approval_points.eligible(cfg, pipelines[name]) and (planned(name) or not reason)

    # A checkout preference may yield to policy or risk. An explicit command-line choice cannot.
    order = [cfg["default_pipeline"], *sorted(pipelines, key=lambda name: not planned(name))]
    if preferred := cfg.get("verrun", {}).get("preferred_pipeline"):
        order.insert(0, preferred)
    found = next((name for name in order if lawful(name)), None)
    if wanted is None:
        require(found, f"No pipeline can run this task. {reason or 'Project policy requires another provider to review'}. "
                       "Add a pipeline with a plan stage and the required reviewer under [pipelines].")
        return found
    require(wanted in pipelines, f"Unknown pipeline {wanted!r}. Choose one of {', '.join(pipelines)}.")
    if lawful(wanted):
        return wanted
    problem = (f"it has no plan stage. {reason}" if reason and not planned(wanted)
               else "project policy requires another provider to review")
    onward = (f"Leave out --pipeline, or use --pipeline {found}." if found
              else "No configured pipeline fits. Check [pipelines].")
    raise Blocked(f"Pipeline {wanted} cannot run this task: {problem}. {onward}")


def resolve(cfg, kind, *, pipeline=None, risk=None, deletes=False, test_updates=False, ask_at=(), preserve=False):
    require(kind in KINDS, f"Unknown task kind {kind!r}. Choose one of {', '.join(KINDS)}.")
    require(risk is None or risk in RISKS, f"Unknown risk {risk!r}. Choose one of {', '.join(RISKS)}.")
    points = approval_points.POINTS
    require(all(name in points for name in ask_at), f"Choose approvals from {', '.join(points)}.")
    verification = _verification(cfg, kind, deletes, test_updates, preserve)
    name = _pipeline(cfg, pipeline, _plan_reason(cfg, kind, risk, deletes, test_updates, ask_at))
    planned = cfg["pipelines"][name].get("plan", True)
    asked = {*ask_at, *approval_points.required_points(cfg)}
    if planned and approval_points.required(cfg, "plan"):
        asked.add("plan")
    return Choice(name, verification, tuple(point for point in points if point in asked), planned)
