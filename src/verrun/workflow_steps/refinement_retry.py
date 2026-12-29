"""Refinement refusals that may share one correction and how to preserve the first draft."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import re

from ..call_budget import LimitReached
from ..intake import MissingTitle, OversizedScope
from ..task_views.stop_decisions import Stop, continuation_decision


# The refusal of a refined specification that lacks required sections, as validate_refinement words it.
MISSING_SECTIONS = re.compile(r"Refined specification is missing required sections \((.+)\)")
# The refusal of a refined title, as intake.clean_title words it. A missing title ("a title is required") is another kind.
TITLE_REFUSED = re.compile(re.escape("Invalid refinement title: at most 60 characters on one line"))
EMPTY_IMPLEMENTATION = "A ready specification requires concrete implementation scope"


@dataclass(frozen=True)
class Refusal:
    reason: str
    sections: str = ""
    keep_draft: bool = False
    general_validation: bool = False

    def advice(self, length=None):
        if self.sections:
            return (f"{self.reason}. Missing sections: {self.sections}. Write the whole specification again, "
                    "with each missing section as its own ## heading.")
        if self.keep_draft and not self.general_validation:
            return (f"{self.reason}. "
                    + (f"The refused title was {length} characters long. " if length is not None else "")
                    + "A title is at most 60 characters on one line, with no final period. "
                    "Write the whole specification again: everything else of it must stay as it is, "
                    "only the title changes.")
        if self.general_validation:
            return (f"{self.reason}. Write the whole specification again and fix this validation error. "
                    "Keep every valid section and path unchanged; if required information is missing, use "
                    "needs_clarification and ask the owner.")
        return (f"{self.reason}. Write the whole specification again. For ready, list the files the change "
                "requires in implementation_files. If the scope is unclear, use needs_clarification "
                "and ask what is missing. Do not invent a file to make the list nonempty.")


def refusal(error, *, automatic):
    """Do not turn unrelated validation or provider stops into another call."""
    reason = str(error)
    if match := MISSING_SECTIONS.fullmatch(reason):
        return Refusal(reason, sections=match.group(1))
    if TITLE_REFUSED.fullmatch(reason) or (isinstance(error, MissingTitle) and automatic):
        return Refusal(reason, keep_draft=True)
    if reason == EMPTY_IMPLEMENTATION:
        return Refusal(reason)
    if automatic and not isinstance(error, OversizedScope):
        code = getattr(error, "code", None)
        decision = continuation_decision(
            Stop("BLOCKED", resume_stage="REFINING", reason=reason, event_code=code),
            calls_remaining_in_allowance=1,
            calls_needed=1,
        )
        if decision.action in {"retry_refinement_once", "retry_invalid_answer_once"}:
            return Refusal(reason, keep_draft=True, general_validation=True)
    return None


@contextmanager
def refinement_attempt(previous):
    """Keep a first refusal outside the result cache until its one correction can run."""
    if previous is not None and previous.is_file():
        previous = previous.replace(previous.with_suffix(".refused"))
    try:
        yield
    except LimitReached:
        previous = None  # no correction started, even if this is another pause at the same limit
        raise
    finally:
        if previous is not None:
            previous.unlink(missing_ok=True)


def refused_title_length(item, saved):
    """The length of the title that was refused, as clean_title judged it (without surrounding space and a final
    period). It is read from the raw answer: the answer in hand, or else the deliverable saved before it was judged."""
    title = None
    if isinstance(item, dict) and isinstance(item.get("refinement"), dict):
        title = item["refinement"].get("title")
    if not isinstance(title, str) and saved is not None:
        try:
            title = json.loads(saved.read_text())["result"]["refinement"]["title"]
        except (OSError, ValueError, KeyError, TypeError):
            title = None
    if not isinstance(title, str):
        return None
    return len(title.strip().rstrip(".").rstrip())


def refused_specification(item, content, saved):
    """The refused answer as text for the next attempt: its refinement fields and its specification. It is read from
    the answer in hand, or else from the deliverable saved before it was judged."""
    refinement = item.get("refinement") if isinstance(item, dict) else None
    if saved is not None and (content is None or refinement is None):
        try:
            result = json.loads(saved.read_text())["result"]
        except (OSError, ValueError, KeyError, TypeError):
            result = None
        if isinstance(result, dict):
            if content is None:
                content = result.get("report")
            if refinement is None:
                refinement = result.get("refinement")
    parts = []
    if isinstance(refinement, dict):
        parts.append("Refinement fields (JSON):\n" + json.dumps(refinement, indent=2, ensure_ascii=False))
    if isinstance(content, str):
        parts.append("Specification text:\n" + content)
    return "\n\n".join(parts) or None
