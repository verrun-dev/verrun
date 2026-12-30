"""The acceptance criteria at the final approval, as the approved specification words them. Verrun confirms none.

No model call and no network: only the specification is read, each time the criteria are shown. The engine saves nothing
that ties a criterion to a test, a check or a line of code. A test name, a similar wording and a reviewer's line are
claims of a model, so none of them changes what is said here.
"""
import re

from .core import sha
from .log_safety import redact_history
from .providers import redact
from .scope_mentions import heading_name

UNLINKED = "Verrun does not link tests to individual requirements."
CHECK_EACH = f"Check each requirement against the diff. {UNLINKED}"
LIMIT = 10  # lines shown; the rest are counted
WIDTH = 300  # characters of one shown line, with the mark that says it was cut
NONE = re.compile(r"(none|n/a|not applicable)\.?", re.IGNORECASE)
# A bullet, a heading sign and a tick in front of a criterion are layout. A tick would read as a confirmation.
LAYOUT = re.compile(r"(?:[-*+] |#{3,6} )?(?:(?:\[[ xX]\]|[\u2611\u2705\u2713\u2714]\ufe0f?) )?")
# A numbered line and a table row start a line of their own too, and keep what marks them.
NUMBER = re.compile(r"\d+[.)] |\||\W*AC-?\d+\s*[-.:)*|\u2013\u2014]")


def lines(spec):
    """Every written line of the Acceptance criteria section, in order. A line that goes on from the one above is
    joined to it. The next '## ' heading ends the section, except inside a code block."""
    found, inside, code, new = [], False, False, True
    # No control character may split a credential, and no space may go: 1 3/4 would read as 13/4.
    text = "".join(c for c in spec if c.isprintable() or c in "\t\n\r" or c > "\x7f" and c.isspace())
    for line in redact_history(text).splitlines():
        if line.startswith("## ") and not code:
            inside, new = heading_name(line) == "acceptance criteria", True
        elif inside:
            fence = line.lstrip().startswith(("```", "~~~"))
            code ^= fence
            if fence or not any(c.isalnum() for c in line):
                new = True
                continue
            words = " ".join(line.split())
            layout = LAYOUT.match(words).end()
            if new or layout or NUMBER.match(words):
                found.append(words[layout:])
            else:
                found[-1] += " " + words
            new = False
    found = [redact(line) for line in found]
    if len(found) == 1 and NONE.fullmatch(found[0]):
        return []
    return [line if len(line) <= WIDTH else line[:WIDTH - 1] + "…" for line in found]


def shown(flow, binding, show):
    """The lines of the Criteria row. The specification is held to the one the approval is stored with."""
    try:
        spec = flow.spec_path.read_bytes()
        if sha(spec) != binding.get("task_hash"):
            return ["The specification on disk is not the approved one, so its criteria are not shown."]
        found = lines(spec.decode())
    except (OSError, ValueError):
        return ["The approved specification could not be read, so its criteria are not shown."]
    if not found:
        return ["Verrun found no acceptance criteria in the approved specification."]
    more = [f"  and {len(found) - LIMIT} more: {show}"] if len(found) > LIMIT else []
    report = (flow.data.get("final_review") or {}).get("artifact", {}).get("path")
    review = ["Read the model's assessment in " + flow.shown(report)] if report else []
    return [CHECK_EACH,
            "The approved specification asks for:", *(f"  - {line}" for line in found[:LIMIT]), *more, *review]
