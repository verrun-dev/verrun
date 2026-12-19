"""Presentation for onboarding and workspace checks. Never used for saved files or JSON."""

import sys
import textwrap

from . import progress


def terminal():
    return progress.live(sys.stdout)


def style(text, code):
    return code + text + progress.RESET if progress.coloured(sys.stdout) else text


def heading(text):
    return style(text, progress.BOLD)


def wrap(text, indent="", *, width=78):
    return textwrap.fill(text, width=width, subsequent_indent=indent, break_long_words=False, break_on_hyphens=False)


def confirm(ask, question):
    if ask is None:
        return False
    if terminal():
        question = wrap(question, "  ", width=71)
    return ask(question + " [y/N] ").strip().lower() in {"y", "yes"}


def title(command, root):
    name = f"Verrun {command} · {root}"
    return heading(f"━━ {name} ━━" if terminal() else name)


def command(line):
    return "    " + style(progress.printable(line), progress.BOLD_CYAN)


def next_command(line):
    return command(line) if terminal() else "  " + progress.printable(line)


def path(name):
    directory, slash, filename = progress.printable(str(name)).rpartition("/")
    prefix = style(directory + slash, "\x1b[2m") if directory else slash
    return prefix + heading(filename)


def status(label, *, level="ok", width=0):
    icon, colour = {"ok": ("✓", progress.GREEN_BOLD), "warning": ("⚠", progress.BOLD_YELLOW),
                    "error": ("✗", progress.BOLD_RED)}[level]
    return style(f"{icon} {label:<{width}}", colour)


def file_status(label, name):
    level = "warning" if label in {"missing", "empty"} else "ok"
    return f"  {status(label, level=level, width=8)}  {path(name)}"


def next_steps(lines):
    result = ["", heading("Next")]
    for line in lines:
        reason, sep, action = line.partition(", then: ")
        if terminal() and sep:
            result.append("  " + reason)
            line = action
        result.append(next_command(line))
    return "\n".join(result)
