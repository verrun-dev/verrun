"""The words around init's questions: what each answer does, what Enter means and what follows from it.

Text only. Nothing here reads the repository, writes a file, runs a command or calls a model."""
from . import ui

NOT_NOW = "not now"
CHECKS_LEFT = ("Build checks left for later. Until they are saved, Verrun can only read this repository and draft "
               "documents.")


def rows(choices):
    """Each answer with what it does, for right above the question. Wrapped before it is styled."""
    width = max(len(answer) for answer, _ in choices)
    lines = []
    for answer, effect in choices:
        text = ui.wrap(f"  {answer:<{width}}  {effect}", " " * (width + 4))
        lines.append("  " + ui.heading(answer) + text[2 + len(answer):])
    return "\n".join(lines)


def checks_question(integration):
    return "Enable integration tests and save these build checks?" if integration else "Save these build checks?"


def checks_rows(shared, *, reading_only, unread=0):
    """reading_only: the repository already has the settings a no leaves it with.
    unread: the lines of the proposed file, where the reader has only seen its summary."""
    choices = [("y", f"Save them in {shared}. No build starts now."),
               ("n, Enter", "Not now. Your reading-only setup stays as it is." if reading_only else
                "Not now. Saves a reading-only setup there instead, without build checks.")]
    if unread:
        choices.append(("v", f"View the whole file first, {unread} lines."))
    return rows(choices)
