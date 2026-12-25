"""Terminal presentation for init. Read only the proposed values, never run them."""
import shlex

from . import progress, ui


def checks(shared, quality):
    lines = [ui.heading("Proposed checks") + "  ·  run later in a copy of the repository"]

    def row(label, value):
        prefix = f"  {label:<14}"
        if len(prefix) + ui.visible_length(value) > ui.width(120):
            lines.extend([prefix.rstrip(), "    " + value])
        else:
            lines.append(prefix + value)

    row("File", ui.filename(shared))
    if quality.get("modules"):
        row("Modules", " · ".join(progress.printable(name) for name in quality["modules"]))
    for check in quality["checks"]:
        row("Full check", progress.printable(shlex.join(check["argv"])))
    if quality.get("red", {}).get("argv"):
        row("RED template", progress.printable(shlex.join(quality["red"]["argv"])))
    lines.append("  Saving these settings does not start a build.")
    return "\n".join(lines)


def files(documents, settings, descriptions):
    lines = [ui.heading("Files")]
    width = max(map(len, (*documents, *settings)), default=0)
    for name, state in {**documents, **settings}.items():
        label = "kept" if state.startswith("present") else state.split()[0]
        colour = progress.YELLOW if label in {"missing", "empty"} else progress.GREEN_BOLD
        status = label if label == "kept" else ui.style(label, colour)
        line = "  " + status + " " * max(1, 11 - len(label)) + ui.filename(name)
        if name in descriptions:
            detail = descriptions[name]
            line += (" " * (width - len(name)) + "  ·  " if 17 + width + len(detail) <= ui.width(120)
                     else "\n      ·  ") + detail
        lines.append(line)
    return lines
