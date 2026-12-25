"""One editable description of a task, whether it began as the owner's idea or as a suggestion. No input or output here."""
from dataclasses import dataclass, replace
import re

from .providers import redact

CONFIRMED, SUGGESTED, OPEN = "confirmed", "suggested", "open"
MAX_BYTES = 32_768  # what register accepts
# A value typed into an answer, as in password=... or https://user:value@host. Known key formats are found by redact.
TYPED_SECRET = re.compile(r"(?:passw(?:or)?d|passord|secret|token|api[_-]?key)=[^\s=]{6,}|://[^\s/:@]+:[^\s/@]+@", re.I)
SECRET_REFUSED = "This looks like a password, key or token. It was not kept. Say where it is stored instead."


@dataclass(frozen=True)
class Question:
    key: str
    label: str
    ask: str
    several: bool = False


@dataclass(frozen=True)
class Answer:
    lines: tuple = ()
    state: str = OPEN


@dataclass(frozen=True)
class UseCase:
    kind: str
    request: str
    answers: tuple  # one Answer for each of questions(kind), in that order
    evidence: tuple = ()  # what the controller found in the source, never an answer of the owner
    files: tuple = ()
    conditions: tuple = ()  # what the suggestion says must come first, and when to stop


PURPOSE = Question("purpose", "User and purpose", "Who needs this, and why?")
KEEP = Question("keep", "Must stay the same", "Which existing behaviour or contract must not change?")
CRITERIA = Question("criteria", "Acceptance criteria", "How will you check that it works? One check per line.", True)
OUTSIDE = Question("outside", "Out of scope", "What is not part of this task?")
FEATURE = (PURPOSE,
           Question("flow", "Normal flow", "What goes in, what happens and what comes out? Give one example."),
           Question("failure", "Failure case", "What can go wrong, and what should happen then?"),
           KEEP,
           Question("data", "Data and integrations", "What is stored or sent to another system, and what must not be logged?"),
           CRITERIA, OUTSIDE)
BUG = (Question("purpose", "Effect", "Who is affected, and why does it matter?"),
       Question("steps", "How to reproduce", "Which input or steps show the problem, and what happens now?"),
       Question("expected", "Expected result", "What should happen instead?"),
       KEEP, CRITERIA, OUTSIDE)
OTHER = (PURPOSE, KEEP, CRITERIA, OUTSIDE)


def questions(kind):
    """Only what can change the solution or its acceptance for this kind of task."""
    return {"feature": FEATURE, "bug": BUG}.get(kind, OTHER)


def from_request(kind, request):
    return UseCase(kind, request.strip(), tuple(Answer() for _ in questions(kind)))


def from_suggestion(item):
    """The same description, with the suggestion's own words marked as suggested until the owner decides."""
    offered = {"purpose": item["benefit"], "criteria": item["verification"]}
    return UseCase(item["kind"], item["request"].strip(),
                   tuple(Answer((offered[q.key],), SUGGESTED) if offered.get(q.key) else Answer()
                         for q in questions(item["kind"])),
                   tuple(item["evidence"]), tuple(item["files"]),
                   tuple(f"{label}: {item[key]}" for key, label in (("first", "Do first"), ("stop", "Stop if"))
                         if item.get(key)))


def with_answer(case, index, lines):
    """The owner's own words are confirmed. No lines means that the question is left open."""
    answer = Answer(tuple(lines), CONFIRMED) if lines else Answer()
    return replace(case, answers=(*case.answers[:index], answer, *case.answers[index + 1:]))


def confirmed(case, index):
    return with_answer(case, index, case.answers[index].lines)


def problem(text):
    """Why a text cannot be kept, or None. The text itself is never repeated."""
    if redact(text) != text:
        return SECRET_REFUSED
    if any(not (char.isprintable() or char == "\n") for char in text):
        return "This holds control characters. Type it as plain text."
    if len(text.encode()) > MAX_BYTES:
        return "The description is over 32 KB. Shorten an answer."
    return None


def typed_problem(text):
    """The same for one answer as it is typed. A request can quote password=... from the code, an answer need not."""
    return SECRET_REFUSED if TYPED_SECRET.search(text) else problem(text)


def shown_lines(question, answer):
    """Criteria are numbered as the specification numbers them, so that later stages can refer to them."""
    if question.several:
        return [f"AC{number}. {line}" for number, line in enumerate(answer.lines, 1)]
    return list(answer.lines)


def request_text(case, start):
    """What is registered and what refinement reads. An untouched description is the original request, unchanged:
    a direct registration and a recorded suggestion are then recognised exactly as without the questions."""
    if case.answers == start.answers and (case.request == start.request or not case.evidence):
        return case.request
    groups = {CONFIRMED: [], SUGGESTED: [], OPEN: []}
    for question, answer in zip(questions(case.kind), case.answers, strict=True):
        lines = shown_lines(question, answer)
        if question.several and lines:
            groups[answer.state] += [f"- {question.label}:", *(f"  - {line}" for line in lines)]
        else:
            groups[answer.state].append(f"- {question.label}" + (f": {lines[0]}" if lines else ""))
    result = [case.request]
    for state, title in ((CONFIRMED, "Confirmed by the owner"),
                         (SUGGESTED, "Suggested by a model, not confirmed by the owner"),
                         (OPEN, "Not answered by the owner. Record any assumption under Uncertainties")):
        if groups[state]:
            result += ["", f"### {title}", "", *groups[state]]
    if case.evidence:
        result += ["", "### Found in the source when the suggestion was made. Check it again", "",
                   *(f"- {entry}" for entry in case.evidence)]
    if case.conditions:
        result += ["", "### Conditions the suggestion gave, not confirmed by the owner", "",
                   *(f"- {entry}" for entry in case.conditions)]
    if case.files:
        result += ["", "### Files the suggestion expected to change, not approved", "",
                   *(f"- {name}" for name in case.files)]
    return "\n".join(result)
