"""Presentation for onboarding and workspace checks. Never used for saved files or JSON."""
from pathlib import Path
import os
import re
import shutil
import sys
import textwrap

from . import progress, terminal_blocks

DIM = "\x1b[2m"
BADGES = {"ok": ("✓", progress.GREEN_BOLD), "warn": ("⚠", "\x1b[1;33m"),
          "error": ("✗", "\x1b[1;31m"), "muted": ("", DIM)}


class PlainProgress:
    """Keep the live renderer from emitting cursor controls on CI or a JSON command's stderr."""
    def __init__(self, stream):
        self.write, self.flush = stream.write, stream.flush

    def isatty(self):
        return False


def in_ci():
    return any(os.environ.get(key) for key in progress.CI_VARIABLES)


def progress_stream(quiet=False):
    target = sys.stderr if quiet else sys.stdout
    if quiet or in_ci():
        return PlainProgress(target)
    return target


def terminal():
    return progress.live(sys.stdout)


def enabled(stream=None):
    return progress.coloured(sys.stdout if stream is None else stream)


def width(cap=84):
    return min(cap, shutil.get_terminal_size((80, 24)).columns)


def style(text, code):
    return code + text + progress.RESET if enabled() else text


def heading(text):
    return style(text, progress.BOLD)


def muted(text):
    return style(text, DIM)


def visible_length(text):
    return len(re.sub(r"\x1b\[[0-9;]*m", "", text))


def wrap(text, continuation="", *, indent="", subsequent_indent=None, width=None):
    """Wrap before styling. The legacy second positional argument indents only continuation lines."""
    following = (continuation or indent) if subsequent_indent is None else subsequent_indent
    columns = width or min(84, shutil.get_terminal_size((80, 24)).columns)
    return "\n".join(textwrap.fill(line, width=columns, initial_indent=indent, subsequent_indent=following,
                                    break_long_words=False, break_on_hyphens=False)
                     for line in text.split("\n"))


def panel(body, label="", *, rules_only=False):
    if not terminal() or in_ci():
        return body
    return terminal_blocks.frame(body, width(112), label=label, rules_only=rules_only)


def help_panel(text):
    lines = []
    for line in text.rstrip("\n").split("\n"):
        if line.startswith("usage: "):
            line = style(line, progress.BOLD_CYAN)
        elif line.endswith(":") and not line.startswith(" "):
            line = heading(line)
        lines.append(line)
    return panel("\n".join(lines), "Help", rules_only=True)


def filename(name):
    return style(progress.printable(name), "\x1b[95m") if terminal() else path(name)


def header(command, project, subtitle=None):
    project = Path(project)
    name = f"Verrun {command} · {progress.printable(project.name or str(project))}"
    if terminal() and not in_ci():
        line = terminal_blocks.frame(heading(name), width(78) + 1)
        return line + ("\n" + muted(wrap(subtitle, indent="  ")) if subtitle else "")
    line = muted("━━") + " " + heading(name) + " " + muted("━" * max(2, width(78) - len(name) - 4))
    return line + ("\n" + muted(wrap(subtitle, indent="  ")) if subtitle else "")


def title(command, root):
    return header(command, root)


def badge(kind, text):
    icon, code = BADGES[kind]
    return style(f"{icon} {text}" if icon else text, code)


def status(label, *, level="ok", width=0):
    return badge("warn" if level == "warning" else level, f"{label:<{width}}")


def footer(status, title, detail=None, *, rule=False):
    text = badge(status, title) + (f" · {detail}" if detail else "")
    return text + ("\n" + muted("─" * width(78)) + "\n" if rule else "")


def command(line):
    return "    " + style(progress.printable(line), progress.BOLD_CYAN)


def cmd_block(items):
    """Only the command occupies the command column. A long explanation gets its own comment line."""
    items = list(items)
    column = max((len(line) for line, _ in items), default=0) + 3
    lines = []
    for line, comment in items:
        action = command(line)
        if comment:
            note = "# " + progress.printable(comment)
            if 4 + column + len(note) <= width():
                action += " " * (column - len(line)) + muted(note)
            else:
                action += "\n" + muted(wrap(note, indent="    ", subsequent_indent="    # "))
        lines.append(action)
    return "\n".join(lines)


def next_command(line):
    return command(line) if terminal() else "  " + progress.printable(line)


def fmt_path(path, *, home=None, max_dir=36):
    """Shorten binary directories on screen. max_dir=None keeps the full absolute path."""
    text = progress.printable(str(path))
    if max_dir is not None:
        try:
            prefix = str(Path.home() if home is None else home).rstrip("/") + "/"
        except RuntimeError:  # no HOME and no user record, as in an isolated build: the path is shown as it is
            prefix = None
        if prefix and text.startswith(prefix):
            text = "~/" + text[len(prefix):]
    directory, slash, filename = text.rpartition("/")
    if max_dir is not None and len(directory + slash) > max_dir:
        parts = directory.split("/")
        if len(parts) > 3:
            directory = "/".join([*parts[:2], "…", parts[-1]])
        if len(directory + slash) > max_dir:
            directory = "…/" + parts[-1] if len(parts[-1]) + 3 <= max_dir else "…"
    return (muted(directory + slash) if directory else slash) + heading(filename)


def path(name):
    return fmt_path(name, max_dir=None)


def file_status(label, name):
    level = "warning" if label in {"missing", "empty"} else "ok"
    return f"  {status(label, level=level, width=8)}  {filename(name)}"


def next_steps(lines):
    result = ["", heading("Next")]
    for line in lines:
        reason, sep, action = line.partition(", then: ")
        if sep:
            result.append("  " + reason + ", then:")
            line = action
        result.append(command(line))
    if terminal() and not in_ci():
        return "\n" + panel("\n".join(result[1:]), rules_only=True)
    return "\n".join(result)


def ask_yes_no(ask, question, *, default=False, out=print, attempts=2, explain_default=False):
    """Only an explicit yes or an offered yes default can grant permission. attempts counts retries."""
    if ask is None:
        return False
    prompt = wrap(f"? {question.rstrip('?')}? {'[Y/n]' if default else '[y/N]'}:", "  ")
    if explain_default and terminal():
        prompt = style(prompt, progress.BOLD_YELLOW) + heading(f" (Enter = {'Yes' if default else 'No'})  > ")
    else:
        prompt = style(prompt, progress.BOLD_YELLOW) + " "
    for attempt in range(attempts + 1):
        answer = ask(prompt).strip().lower()
        if not answer:
            return default
        if answer in {"y", "yes", "n", "no"}:
            return answer in {"y", "yes"}
        hint = f"Answer y or n (Enter = {'yes' if default else 'no'})." if attempt < attempts else "No answer accepted."
        out(style(f"  ↳ {hint}", progress.YELLOW))
    return False


def confirm(ask, question):
    return ask_yes_no(ask, question)


def ask_choice(ask, prompt, options, *, default=0, out=print, attempts=2):
    """A default is a name or a zero-based index. None means no default. No fallback on invalid input."""
    pairs = [(item, "") if isinstance(item, str) else item for item in options]
    names = [name for name, _ in pairs]
    if not names or ask is None:
        return None
    if isinstance(default, str):
        default = names.index(default)
    for number, (name, detail) in enumerate(pairs, 1):
        row = f"  {number}. {name:<{max(map(len, names))}}"
        out(wrap(row + f"  ({detail})", " " * (len(row) + 2)) if detail else row.rstrip())
    hint = f", default: {default + 1} · {names[default]}" if default is not None else ""
    question = wrap(f"› {prompt} (1-{len(names)} or name{hint}):", "  ")
    aliases = {key: name for i, name in enumerate(names, 1) for key in (name.casefold(), str(i))}
    for attempt in range(attempts + 1):
        answer = ask(style(question, progress.BOLD_YELLOW) + " ").strip().casefold()
        if not answer:
            return names[default] if default is not None else None
        if answer in aliases:
            return aliases[answer]
        hint = f"Choose 1-{len(names)} or a name above." if attempt < attempts else "Too many invalid answers."
        out(style(f"  ↳ {hint}", progress.YELLOW))
    return None


def role_table(providers, roles, statuses):
    """Only selectable providers are numbered, in the same order as the input parser."""
    states = {name: statuses.get(name, "signed in") for name in providers}
    labels = {name: "catalog ready" if state == "model catalog available" else state for name, state in states.items()}
    col = max([29, *(19 + len(label) for label in labels.values())])
    lines = [muted("  #  Provider  Status".ljust(col) + "Assigned roles")]
    for index, name in enumerate(providers, 1):
        assigned = ", ".join(sorted(roles.get(name, ()))) or "no assigned roles"
        kind = "ok" if labels[name] in {"signed in", "catalog ready"} else "warn"
        first = f"  {index}  {heading(name.ljust(8))}  {badge(kind, labels[name])}"
        first += " " * (col - visible_length(first))
        rest = wrap(assigned, indent=" " * col)
        lines.append(first + rest[col:])
    return "\n".join(lines)


def ask_providers(ask, working, known, roles, statuses, *, out=print, attempts=3):
    """Keep selection priority. The first accidental yes earns a free explanation, never a consent."""
    if not working or ask is None:
        return None
    numbers = {str(i): name for i, name in enumerate(working, 1)}
    choices = ", ".join(f"{i}={name}" for i, name in numbers.items())
    out(heading("Providers & roles"))
    out(role_table(working, roles, statuses))
    out("\n" + wrap("Press Enter to keep all available providers. Unselected roles move to your first choice. "
                    "Reviews on the same provider use separate sessions.", indent="  "))
    prompt = wrap("› Providers to use (Enter = all, or names/numbers in priority order):", "  ")
    reminded = False
    errors = 0
    while errors < attempts:
        answer = ask(style(prompt, progress.BOLD_YELLOW) + " ").strip().lower()
        if answer in {"", "all", "*"}:
            return list(working)
        if answer in {"y", "yes"} and not reminded:
            reminded = True
            out(style(wrap(f"  ↳ Did you mean all signed-in providers ({', '.join(working)})?\n"
                           "    Press Enter to confirm, or type names/numbers.", "    "), progress.YELLOW))
            continue
        names = list(dict.fromkeys(numbers.get(word, word) for word in re.split(r"[,\s]+", answer) if word))
        if names and all(name in working for name in names):
            return names
        invalid = next((name for name in names if name not in working), "")
        if invalid in known:
            label = "gemini (agy)" if invalid == "gemini" else invalid
            reason = f"{label} is not signed in here."
        else:
            reason = f"Unknown provider {invalid!r}." if invalid else "No provider selected."
        errors += 1
        hint = (f" Too many invalid answers ({errors}/{attempts})." if errors == attempts
                else f"\n    Available: {choices}. Press Enter for all.")
        out(style(wrap("  ! " + reason + hint, "    "), progress.YELLOW))
    return None
