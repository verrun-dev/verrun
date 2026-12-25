"""Layout only. Keep commands, diagnostics and identifiers intact even on a narrow screen."""
import re
import unicodedata


def columns(line):
    plain = re.sub(r"\x1b\[[0-9;]*m", "", line)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in plain if not unicodedata.combining(c))


def frame(body, width, *, label="", rules_only=False):
    width = min(width - 1, 110)
    if not body.strip() or width < max(32, columns(label) + 8):
        return body
    title = f"─ {label} " if label else ""
    top = "╭" + title + "─" * (width - 2 - columns(title)) + "╮"
    bottom = "╰" + "─" * (width - 2) + "╯"
    lines = body.split("\n")
    lengths = [columns(line) for line in lines]
    # A copied shell command must never pick up a trailing border. Leave wide tables open too.
    if not rules_only and "\t" not in body and max(lengths) <= width - 6:
        body = "\n".join("│  " + line + " " * (width - 4 - size) + "│" for line, size in zip(lines, lengths))
    return "\n".join((top, body, bottom))
