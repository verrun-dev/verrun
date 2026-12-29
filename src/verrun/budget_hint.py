"""Read-only explanations of model call limits and next-round budget summaries.

No call reservations or approvals are created or mutated here.
"""
from dataclasses import dataclass
from pathlib import Path
import re

from .stop_notes import MAX_AUTO_CONTINUATIONS

CALL_LIMIT = re.compile(r"Model call limit reached: (\d+) of (\d+) used")
EXTRA_CALLS = re.compile(r"Waiting for your yes to (\d+) model call")
DEFAULT_CORRECTION_ITERATIONS = 2


def call_bounds(cfg, *, planned, security_review, has_tests=True, verification="red"):
    """Return (planned_total, worst_case_total) model calls over a task's history.

    Pure calculation from configuration and task route:
      - k = max_correction_iterations (default 2)
      - R_plan = (3 if security_review else 2) if planned else 0
      - R_final = 2 if security_review else 1
      - writer_attempts = 1 + k (initial write plus up to k rejected-proposal retries)
      - test_blame = 1 when has_tests and verification != "red"
    """
    verrun_cfg = cfg.get("verrun") if isinstance(cfg, dict) else None
    raw_k = verrun_cfg.get("max_correction_iterations", DEFAULT_CORRECTION_ITERATIONS) if isinstance(verrun_cfg, dict) else DEFAULT_CORRECTION_ITERATIONS
    k = raw_k if type(raw_k) is int and raw_k >= 0 else DEFAULT_CORRECTION_ITERATIONS
    r_plan = (3 if security_review else 2) if planned else 0
    r_final = 2 if security_review else 1
    writer_attempts = 1 + k
    test_blame = 1 if (has_tests and verification != "red") else 0

    planned_total = 1 + ((1 + r_plan) if planned else 0) + (1 if has_tests else 0) + 1 + r_final

    refine_max = 2
    plan_max = ((2 + k) * (1 + r_plan) + 1) if planned else 0
    tests_max = (1 + k) if has_tests else 0
    impl_max = writer_attempts + (writer_attempts if k > 0 else 0) + k * (writer_attempts + test_blame)
    final_max = (
        r_final
        + k * ((1 if has_tests else 0) + writer_attempts + r_final)
        + ((2 + r_final) if (has_tests and k > 0) else 0)
    )
    worst_case_total = refine_max + plan_max + tests_max + impl_max + final_max + MAX_AUTO_CONTINUATIONS
    return planned_total, worst_case_total


def task_call_bounds(flow):
    """Best-effort (planned_total, worst_case_total) from a workflow or minimal fake namespace."""
    cfg = getattr(flow, "cfg", None)
    data = getattr(flow, "data", None)
    planned_fn = getattr(flow, "planned", None)
    security_fn = getattr(flow, "security_review", None)
    if not isinstance(cfg, dict) or not isinstance(data, dict) or not callable(planned_fn) or not callable(security_fn):
        return None
    detail = data.get("refinement")
    if isinstance(detail, dict):
        has_tests = bool(detail.get("test_files"))
        verification = detail.get("verification") or "red"
        return call_bounds(cfg, planned=bool(planned_fn()), security_review=bool(security_fn()),
                           has_tests=has_tests, verification=verification)
    return call_bounds(cfg, planned=True, security_review=True, has_tests=True, verification="green")


@dataclass(frozen=True)
class RoundBudget:
    """Typed summary of what the engine knows about the next complete model round.

    None means unknown (for example legacy grants without model_calls or stale refused_batch);
    0 means explicitly zero calls needed (for example a build check or completed stage).
    """
    stage: str | None
    reason: str | None
    purpose: str | None
    used: int
    reserved: int | None
    needed: int | None
    extra: int | None
    limit: int | None
    minimum_total: int | None
    recommended_action: str | None

    def to_dict(self):
        return {
            "stage": self.stage,
            "reason": self.reason,
            "purpose": self.purpose,
            "used": self.used,
            "reserved": self.reserved,
            "needed": self.needed,
            "extra": self.extra,
            "limit": self.limit,
            "minimum_total": self.minimum_total,
            "recommended_action": self.recommended_action,
        }


def round_purpose(calls):
    """Human-readable English label describing a group of model calls."""
    stages = []
    for item in calls or ():
        stage = item.get("stage") if isinstance(item, dict) else item
        if isinstance(stage, str) and stage and stage not in stages:
            stages.append(stage)
    stage_set = set(stages)
    if not stage_set:
        return None
    if "consolidate" in stage_set and stage_set & {"rereview", "review"}:
        return "plan revision and review"
    if "tests" in stage_set and "correct" in stage_set and "final-review" in stage_set:
        return "test and implementation corrections and final review"
    if "tests" in stage_set and "final-review" in stage_set:
        return "test correction and final review"
    if "correct" in stage_set and "final-review" in stage_set:
        return "correction and final review"
    if "implement" in stage_set and "final-review" in stage_set:
        return "implementation and final review"
    labels = {
        "final-review": "final review",
        "review": "plan review",
        "rereview": "plan review",
        "consolidate": "plan revision",
        "correct": "correction",
        "tests": "tests",
        "implement": "implementation",
        "refine": "refinement",
        "plan": "plan",
    }
    if len(stages) == 1 and stages[0] in labels:
        return labels[stages[0]]
    return ", ".join(labels.get(stage, stage) for stage in stages)


def compute_round_budget(*, stage, used, allowance, needed, limit=None, stop_code=None,
                         stopped=None, purpose=None, active=False, unknown_outcome=False,
                         extra_override=None):
    """Pure calculation of the next complete round without double-counting reserved calls."""
    reserved = None
    if isinstance(allowance, dict):
        planned = allowance.get("planned") or {}
        started = allowance.get("started") or {}
        reserved = sum(max(0, count - started.get(name, 0)) for name, count in planned.items()
                       if type(count) is int)
    if needed is None:
        extra = extra_override if type(extra_override) is int and extra_override >= 0 else None
        minimum_total = None
    elif needed == 0:
        extra = 0 if reserved is not None else None
        minimum_total = None
    else:
        if extra_override is not None and type(extra_override) is int and extra_override >= 0:
            extra = extra_override
            minimum_total = used + (reserved or 0) + extra
        elif reserved is not None:
            extra = max(0, needed - reserved)
            minimum_total = used + max(needed, reserved)
        else:
            extra = None
            minimum_total = used + needed

    reason = None
    stopped_text = stopped or ""
    if active:
        reason = "active_run"
    elif unknown_outcome:
        reason = "unknown_outcome"
    elif stop_code not in {None, "call_limit", "paused", "blocked", "failed"}:
        # A source change or owner decision takes precedence over an old budget note.
        reason = None
    elif stop_code == "call_limit" or CALL_LIMIT.search(stopped_text):
        reason = "call_limit"
    elif EXTRA_CALLS.match(stopped_text):
        reason = "extra_calls"

    if active:
        action = "wait_for_active_run"
    elif unknown_outcome:
        action = "confirm_interruption_at_terminal"
    elif reason == "call_limit":
        action = "resume_with_limit"
    elif reason == "extra_calls":
        action = "approve_extra_calls"
    elif needed == 0:
        action = "none"
    else:
        action = None

    return RoundBudget(
        stage=stage,
        reason=reason,
        purpose=purpose,
        used=used,
        reserved=reserved,
        needed=needed,
        extra=extra,
        limit=limit,
        minimum_total=minimum_total,
        recommended_action=action,
    )


def _state_snapshot(flow):
    data = getattr(flow, "data", None)
    if not isinstance(data, dict):
        return None
    allowance = data.get("model_calls")
    planned = dict(sorted((allowance.get("planned") or {}).items())) if isinstance(allowance, dict) else None
    started = dict(sorted((allowance.get("started") or {}).items())) if isinstance(allowance, dict) else None
    return {
        "stage": data.get("stage"),
        "policy_hash": data.get("policy_hash"),
        "task_hash": data.get("task_hash"),
        "baseline_fingerprint": (data.get("baseline") or {}).get("fingerprint") if isinstance(data.get("baseline"), dict) else None,
        "planned": planned,
        "started": started,
        "extra": allowance.get("extra") if isinstance(allowance, dict) else None,
        "clarified_unfinished": tuple(data.get("clarified_unfinished") or ()),
    }


def _settings_snapshot(flow):
    """Bind the question to both settings files, including personal permissions."""
    root = getattr(flow, "root", None)
    if root is None:
        return None
    from .core import Blocked, sha
    directory = Path(root) / ".verrun"
    try:
        shared = sha((directory / "verrun.toml").read_bytes())
        try:
            personal = sha((directory / "verrun.local.toml").read_bytes())
        except FileNotFoundError:
            personal = None
        return shared, personal
    except OSError as error:
        raise Blocked("Could not verify project settings during confirmation.") from error


def confirmation_snapshot(flow, *, extra=0, calls=(), ahead=0):
    """Capture binding, policy, role config, reservations and call counts before prompting."""
    return {
        "binding": flow.binding(diff=True),
        "limit": getattr(flow, "call_limit", None),
        "ahead": ahead,
        "extra": extra,
        "state": _state_snapshot(flow),
        "settings": _settings_snapshot(flow),
        "calls": tuple(
            (c.get("stage"), c.get("role"), c.get("provider"), c.get("model"), c.get("effort"))
            for c in (calls or ()) if isinstance(c, dict)
        ),
    }


def refused_calls(batch, stage, candidate):
    """Only an intact reservation for this candidate and checkpoint is evidence of round size."""
    if not isinstance(batch, dict) or batch.get("stage", "FINAL_REVIEW") != stage:
        return None
    calls = batch.get("calls")
    if type(calls) is int and calls > 0 and candidate and batch.get("candidate") == candidate:
        return calls
    return None


@dataclass(frozen=True)
class BudgetStop:
    used: int
    needed: int | None
    cap: int | None = None
    reserved: int = 0

    def explanation(self):
        text = f"N is the most calls the task may use in all. It has used {self.used}."
        if self.needed:
            text += f" It needs {self.needed} more."
        if self.reserved:
            text += f" Already approved within that count: {self.reserved}."
        if self.cap is not None:
            text += f" Current limit: {self.cap}. This round needs a total of at least {self.used + self.needed} calls."
        return text + " Raising the limit is your decision."


def stop(reason, total, limit, estimate, batch=None):
    """Resolve a limit stop lazily. Owner approval alone is not a budget stop."""
    if match := CALL_LIMIT.search(reason):
        used, cap = map(int, match.groups())
        needed, refused = estimate()
        if refused and used == total and cap == limit and used <= cap < used + needed:
            return BudgetStop(used, needed, cap)
        return BudgetStop(used, needed)
    if (match := EXTRA_CALLS.match(reason)) and limit is not None:
        calls, refused = estimate()
        requested = int(match.group(1))
        if refused and batch and "reserved" in batch:
            reserved = batch["reserved"]
            if (type(reserved) is int and reserved >= 0 and batch.get("used") == total
                    and batch.get("limit") == limit and requested == calls and total + reserved + calls > limit):
                return BudgetStop(total, calls + reserved, limit, reserved)
            refused = False
        needed = max(requested, calls or 0)
        if total + needed > limit:
            exact = refused and needed == calls and total <= limit
            return BudgetStop(total, needed, limit if exact else None)
    return None
