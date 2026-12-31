"""The one place that chooses how a planned part is verified under the project's policy.

    choose(cfg, kind, deletes=False, preserve=False) -> "green", "preserve" or "red"

It never lowers a requirement. A combination no refinement could pass raises VerificationConflict, so that
planning stops instead of asking a model to correct what only the owner can change.
"""
from ..kernel.errors import Blocked
from . import approval_points

_NO_RED = (
    "This project requires RED verification. A refactoring that keeps behavior has no failing test to show, so its "
    'parts cannot be approved. Ask the team to set verification = "preserve" under [strictness]. Features must '
    "then still show RED. If the request changes behavior, run it as a feature.")
_NO_REPORTS = (
    "Preserve verification compares test reports before and after the change, but no check has reports. "
    "Add reports to a check under [[quality.checks]] in .verrun/verrun.toml.")
_FEATURE_DELETES = (
    "The plan deletes source files, and only a refactoring can do that. Run the removal as a separate refactor, "
    "or say in the feature request that the old files must stay.")


class VerificationConflict(Blocked):
    """Only a changed policy, setup or request can resolve this. Another model answer cannot."""


def choose(cfg, kind, *, deletes=False, preserve=False):
    policy = approval_points.gates(cfg)

    def accepts(mode):
        return policy is None or policy.accepts_verification(mode)

    if kind != "refactor":
        if deletes:
            raise VerificationConflict(_FEATURE_DELETES)
        # Preserve is for refactoring only. Above GREEN, a feature therefore has to show RED.
        return "green" if accepts("green") else "red"
    if not deletes and not preserve and accepts("green"):
        return "green"
    if not accepts("preserve"):
        raise VerificationConflict(_NO_RED)
    if not any(check.get("reports") for check in cfg["quality"].get("checks") or ()):
        raise VerificationConflict(_NO_REPORTS)
    return "preserve"
