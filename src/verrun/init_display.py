"""Terminal presentation for init. Read only the proposed values, never run them."""
import shlex

from . import progress, ui


def commands(quality):
    """Every command of [quality] with its label: all that Verrun would run in this project."""
    found = [("Prepare", item["argv"]) for item in quality.get("prepare", [])]
    found += [("Full check", item["argv"]) for item in quality["checks"]]
    if quality.get("red", {}).get("argv"):
        found.append(("Single test", quality["red"]["argv"]))
    found += [("Derived files", item["argv"]) for item in quality.get("derived", [])]
    if quality.get("diff"):
        found.append(("Diff check", quality["diff"]))
    return [(label, ui.single_line(shlex.join(argv))) for label, argv in found]


def checks(shared, quality, *, workspace=None, classification=None):
    """What a yes saves, in short: every command, the files each copy gets, and what counts as source, tests and
    documents. A long value is wrapped between words and never cut."""
    columns = ui.width(110) - 1
    title = "Proposed checks"
    lines = [ui.heading(title) + ui.wrap(f"{title}  ·  run later in a copy of the repository", "  ")[len(title):]]

    def row(label, value):
        prefix, size = f"  {label:<14}", ui.visible_length(value)
        if len(prefix) + size <= columns:
            lines.append(prefix + value)
        elif 4 + size <= columns:
            lines.extend([prefix.rstrip(), "    " + value])
        else:
            lines.extend([prefix.rstrip(), ui.wrap(value, indent="    ", subsequent_indent="      ", width=columns)])

    def names(values):
        return " · ".join(ui.single_line(value) for value in values)

    row("File", ui.path(shared) + "  ·  shared through Git")
    if quality.get("modules"):
        row("Modules", names(quality["modules"]))
    if quality.get("runtime_programs"):
        row("Tools", names(quality["runtime_programs"]))
        groups = [g for check in quality["checks"] for g in check.get("reports", {})]
        if groups:
            row("Test reports", names(groups))
    for label, command in commands(quality):
        row(label, command)
    if workspace:
        row("Copied", names([*workspace["files"], *workspace["prefixes"]]))
    if classification:
        row("Source", names([*classification["production_directories"], *classification.get("production_files", [])])
            + f"  ({' '.join(classification['source_extensions'])})")
        if sources := classification.get("production_sources"):
            row("Extra source", f"{len(sources)} individual files in " +
                names(sorted({path.split("/src/")[0] + "/src/" if "/src/" in path
                              else path.rsplit("/", 1)[0] + "/" for path in sources})))
        row("Tests", names([*classification["test_directories"], *classification.get("test_patterns", [])]))
        row("Documents", names([*classification["documentation_files"], *classification["documentation_directories"]]))
    lines.append(ui.wrap("Saving these settings does not start a build."
                         + (" Files named .env* are never copied." if workspace else ""), indent="  ", width=columns))
    return "\n".join(lines)


def files(documents, settings, descriptions):
    lines = [ui.heading("Files")]
    width = max(map(len, (*documents, *settings)), default=0)
    for name, state in {**documents, **settings}.items():
        label = "kept" if state.startswith("present") else state.split()[0]
        colour = progress.YELLOW if label in {"missing", "empty"} else progress.GREEN_BOLD
        status = label if label == "kept" else ui.style(label, colour)
        line = "  " + status + " " * max(1, 11 - len(label)) + ui.path(name)
        if name in descriptions:
            detail = descriptions[name]
            line += (" " * (width - len(name)) + "  ·  " if 17 + width + len(detail) <= ui.width(120)
                     else "\n      ·  ") + detail
        lines.append(line)
    return lines
