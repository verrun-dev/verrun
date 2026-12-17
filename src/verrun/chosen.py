"""The choices the refiner made for the person: the entries of the Uncertainties section of a specification.

No model call and no network: only the specification text is read, each time the entries are shown. Nothing is stored.
"""
import re

from .scope_mentions import heading_name

LIMIT = 8  # entries shown; the rest are counted
WIDTH = 300  # characters of one shown entry
NONE = re.compile(r"^(none|-|n/a|no uncertainties)\.?$", re.IGNORECASE)
ITEM = re.compile(r"^\s*([-*+]|\d+\.)\s+")


def section(spec):
    """The lines of the Uncertainties section: from its '## ' heading to the next '## ' heading."""
    kept, inside = [], False
    for line in spec.splitlines():
        if line.startswith("## "):
            if inside:
                break
            inside = heading_name(line) == "uncertainties"
        elif inside:
            kept.append(line)
    return kept


def listed(lines):
    """One entry per list item; continuation lines join their item. Text before the first item is dropped."""
    found, gap = [], False
    for line in lines:
        match = ITEM.match(line)
        if match:
            found.append(line[match.end():].strip())
            gap = False
        elif not line.strip():
            gap = True
        elif found and (not gap or line[0] in " \t"):
            found[-1] = (found[-1] + " " + line.strip()).strip()
            gap = False
    return found


def paragraphs(lines):
    """One entry per paragraph: text separated by blank lines, joined into one line."""
    found, current = [], []
    for line in [*lines, ""]:
        if line.strip():
            current.append(line.strip())
        elif current:
            found.append(" ".join(current))
            current = []
    return found


def entries(spec):
    """Every entry of the Uncertainties section, as written and on one line each. Empty when it says none."""
    lines = section(spec)
    found = listed(lines) if any(ITEM.match(line) for line in lines) else paragraphs(lines)
    found = [entry for entry in found if entry]
    if len(found) == 1 and NONE.match(found[0]):
        return []
    return found
