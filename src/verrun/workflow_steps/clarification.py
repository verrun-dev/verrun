"""Carry an owner's clarification through a single task's refinement and interruption checkpoints."""
import json
import re

from ..cli_commands.request_input import LIMIT, checked, read_input
from ..core import Blocked, require, safe_path, sha
from .suggestion_reuse import registered_request


def checked_answer(data, text):
    require(data.get("stage") == "REFINED" and not data.get("stale") and not data.get("approvals")
            and not data.get("pending_refinement")
            and (data.get("refinement") or {}).get("outcome") == "needs_clarification",
            "Use --answer only on a task waiting for clarification. Check its status first.")
    require(isinstance(text, str), "Supply a text answer")
    return checked(text).strip()


def original_request(task, directory):
    """Recover the registered request, including --file, without reopening a mutable external file."""
    digest = task.get("intake_hash")
    if not digest:
        return None
    history = safe_path(directory, "history")
    for path in history.glob("spec-*.md"):
        if not re.fullmatch(r"spec-[0-9a-f]{64}\.md", path.name):
            continue
        try:
            spec = read_input(path, LIMIT + 1024)
        except (Blocked, OSError):
            continue
        if path.name != f"spec-{sha(spec.encode())}.md":
            continue
        request = spec.strip() if task.get("imported") else registered_request(task, spec)
        if request and sha(request.encode()) == digest:
            return checked(request)
    return None


def context(task, data, directory, answer):
    """Persist new input with REFINING, so resume reconstructs the same prompt and cache key."""
    pending = (data.get("refinement") or {}).get("outcome") == "needs_clarification"
    require(answer is None or pending, "No open question to answer")
    previous = data.get("refinement_answers", [])
    # A fresh baseline discards a stale scope, but the same task retains the owner's answers.
    if not pending and not previous and (data.get("refinement") or not data.get("runs")):
        return {}
    require(isinstance(previous, list) and all(isinstance(v, str) for v in previous),
            "Invalid saved clarification")
    answers = [checked(v) for v in previous]
    if answer is not None:
        answers.append(checked_answer(data, answer))
    evidence = {}
    if original := original_request(task, directory):
        evidence["Original registered request (keep requirements unless the owner superseded them)"] = original
    if answers:
        require(sum(len(v.encode()) for v in answers) <= LIMIT, "Combined answers exceed 32 KB")
        evidence["Owner answers in order (clarification only, no approval). Incorporate them in the specification"] = (
            json.dumps(answers, ensure_ascii=False))
        if answer is not None:
            data["refinement_answers"] = answers
    return evidence
