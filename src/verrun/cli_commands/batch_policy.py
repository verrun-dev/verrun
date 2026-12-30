"""Project-specific facts for the batch queue, evaluated with the live workflow's role and approval rules.

Every lookup uses the supplied configuration and saved state. None requires a workflow, task lock,
source checkout or provider session.
"""
from types import SimpleNamespace

from .. import call_budget
from ..policy import approval_points
from ..core import INTERRUPTED, VerrunError, assigned_role, profile
from ..provider_contract import valid_model
from ..policy.owner_review import owner_review_only
from ..rules import Rules
from ..workflow_steps import model_roles
from .approval_rules import PERSON_RISKS, untested_production
from .automatic_run import SCOPE_LIMIT_FILES


def _security_review_state(data: dict) -> tuple[bool, bool, bool]:
    """(needed, approved for the verified candidate, saved but not usable) for the task's security review.

    Whether it is needed is the approved risk as the guarded `Rules.security_review` reads it. The engine reuses
    a saved security review only when it approved this exact candidate and stops otherwise, so a saved review
    that does not match is never counted as done."""
    needed = bool(Rules.security_review(SimpleNamespace(data=data)))
    saved = data.get("security_final_review")
    if not needed or not saved:
        return needed, False, False
    approved = model_roles.security_approved(data)
    return needed, approved, not approved


def _next_roles_for_stage(cfg: dict, pipeline_name: str, data: dict) -> list[str]:
    """The roles of the next model call, from the same rule the workflow and the status view use."""
    stage = data.get("resume_stage") if data.get("stage") in INTERRUPTED else data.get("stage")
    if stage == "FINAL_REVIEW" and owner_review_only(cfg, data):
        return []
    pipelines = cfg.get("pipelines") or {}
    planned = bool((pipelines.get(pipeline_name) or {}).get("plan", True))  # as Rules.planned reads it
    security, approved, _ = _security_review_state(data)
    return model_roles.next_roles(stage, planned=planned, security=security,
                                  pending_implementation=bool(data.get("pending_implementation")),
                                  security_approved=approved, scope=data.get("refinement"),
                                  file_rules=cfg.get("file_rules"))


def _consent_roles(cfg, pipeline_name, data, next_roles):
    """Before initial scope approval the CLI checks Claude consent for the entire proposed plan."""
    detail = data.get("refinement") or {}
    if (data.get("stage") != "REFINED" or detail.get("outcome") != "ready"
            or "baseline" in data.get("approvals", {})):
        return next_roles
    security, _, _ = _security_review_state(data)
    planned = Rules.planned(SimpleNamespace(cfg=cfg, pipeline=pipeline_name))
    steps = call_budget.planned_steps(
        reviewers=model_roles.plan_review_roles(security) if planned else None,
        tests=detail.get("test_files"),
        implementer=model_roles.implementer(detail.get("implementation_files"), cfg.get("file_rules")),
        security=security,
        owner_only=owner_review_only(cfg, data),
    )
    return list(dict.fromkeys(role for _, role in steps))


def _role_providers(cfg: dict, pipeline_name: str, roles: list[str], data: dict) -> dict[str, str | None]:
    """Each role's provider as `Workflow.model_for` resolves it, or None when it cannot be resolved."""
    override = data.get("provider_override")
    providers: dict[str, str | None] = {}
    for role in roles:
        provider = None
        if "roles" in cfg:
            try:
                prof = profile(cfg, assigned_role(cfg, pipeline_name, role))
                if override:
                    name = override["provider"]
                    model = override.get("model") or (
                        prof["model"] if name == prof["provider"] else cfg["providers"][name].get("default_model")
                    )
                    if name in cfg["providers"] and valid_model(name, model):
                        provider = name
                else:
                    provider = prof["provider"]
            except (VerrunError, KeyError, TypeError):
                provider = None
        providers[role] = provider
    return providers


def approval_blocker(cfg, task, data, isolated):
    """Approvals an isolated run cannot give, and checkpoints with no ready specification to approve."""
    stage = data["stage"]
    detail = data.get("refinement") or {}
    if stage == "REFINED":
        if detail.get("outcome") != "ready":
            return "refinement_not_ready"
        if "baseline" in data.get("approvals", {}):
            return None
        scope = set(detail.get("test_files") or ()) | set(detail.get("implementation_files") or ())
        if (not isolated or approval_points.required(cfg, "scope") or detail.get("risk") in PERSON_RISKS
                or detail.get("test_updates") and not approval_points.permits_updates(cfg, detail["test_updates"])
                or len(scope) > approval_points.limit(cfg, SCOPE_LIMIT_FILES)
                or Rules.contract_migration_warning(SimpleNamespace(cfg=cfg), detail)
                or untested_production(task.get("kind"), detail, cfg["file_rules"])):
            return "owner_approval_required"
    elif stage in {"PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}:
        kind = "plan" if stage == "PLAN_APPROVAL_REQUIRED" else "final"
        if not isolated or approval_points.required(cfg, kind) or detail.get("risk") in PERSON_RISKS:
            return "owner_approval_required"
    return None
