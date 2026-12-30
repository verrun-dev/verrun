"""Validate an optional specification in an already pinned feature order against today's checkout.

A list of requirement IDs and writer paths alone cannot supply acceptance criteria, a risk assessment
or the appropriate test selector. In their absence the ordinary refiner still has work to do.
"""
import re

from ..cli_commands.request_input import checked
from ..contract.acceptance import check_refinement
from ..intake import HEADINGS, REFINEMENT, validate_refinement
from ..kernel import Blocked, sha
from ..workflow_steps.suggestion_reuse import registered_request


def _complete(report, task_id):
    prefix = f"# {task_id} "
    if not isinstance(report, str) or not report.startswith(prefix):
        return False
    title, *sections = re.split(r"(?m)^## ", checked(report))
    if not title.splitlines()[0][len(prefix):].strip() or len(sections) != len(HEADINGS):
        return False
    for section, expected in zip(sections, HEADINGS):
        heading, _, body = section.partition("\n")
        if heading.strip().casefold() != expected.casefold() or not body.strip():
            return False
    return True


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def examine(flow, part, request, check_pin):
    """A proposal grants no scope. Check the same risk, project policy, paths and test evidence as live refinement."""
    task = flow.task
    spec = part["specification"]
    if (part.get("id") != task["id"] or part.get("spec") != sha(request.encode())
            or not registered_request(task, request) or flow.data.get("refinement_answers")
            or getattr(flow, "refinement_answer", None) is not None
            or not isinstance(spec, dict) or set(spec) != {"refinement", "report"}):
        return None
    report, detail = spec["report"], spec["refinement"]
    try:
        if (not isinstance(detail, dict) or detail.get("outcome") != "ready"
                or set(detail) | {"delete_files", "test_updates", "test_moves"} != set(REFINEMENT["required"])
                or not isinstance(detail.get("test_updates", []), list) or not _complete(report, task["id"])):
            return None
        checked("\n".join(_strings(detail)))
        canonical = validate_refinement(flow.root, flow.cfg, task, flow.chosen(detail), report)
        check_refinement(flow.cfg, canonical, report)
        if not set(canonical["paths"]) <= flow.data["baseline"]["manifest"].keys():
            return None
        check_pin(part, canonical)
        flow.required_test_classes(canonical)
    except (Blocked, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    return report, canonical, detail["implementation_files"]
