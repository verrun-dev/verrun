"""Describe the owner's fixed decisions consistently before a task has a concrete scope."""
from ..policy import approval_points


def scheduled(cfg):
    points = approval_points.required_points(cfg)
    result = ", ".join(points) or "none scheduled"
    if "plan" not in points and approval_points.required(cfg, "plan"):
        result += " (+ plan if created)"
    return result
