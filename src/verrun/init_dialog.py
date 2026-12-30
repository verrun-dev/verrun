"""The words around init's questions: what each answer does, what Enter means and what follows from it.

Text only. Nothing here reads the repository, writes a file, runs a command or calls a model."""
from enum import Enum
from typing import NamedTuple

from . import ui


class Checks(Enum):
    """What became of the build checks in this run. Only SAVED counts as true: the proposal was written."""
    SAVED = "saved"      # a yes at the question or in the command
    KEPT = "kept"        # the repository has build checks already, so none were proposed
    LATER = "later"      # proposed, and the owner did not say yes
    UNASKED = "unasked"  # proposed where nobody could answer
    EMPTY = "empty"      # nothing to build or test yet
    NONE = "none"        # no checks that could be proposed, or none that can verify this repository
    CHANGED = "changed"  # someone else changed the settings while init was running, and theirs are kept

    def __bool__(self):
        return self is Checks.SAVED


# How init ends without build checks: the kind of status, its title and detail, and when to run init again.
ENDINGS = {
    Checks.LATER: ("ok", "Init complete", "reading only, build checks left for later",
                   "Run init again when you want to save them."),
    Checks.EMPTY: ("ok", "Init complete", "reading only, nothing to build yet",
                   "When you have added code and tests, run init again to configure checks."),
    Checks.UNASKED: ("warn", "Context only", "build checks missing",
                     "Run init in a terminal to decide on the proposed build checks."),
    Checks.NONE: ("warn", "Context only", "build checks missing",
                  "When the reason given above is solved, run init again to configure checks."),
}
NOT_NOW = "not now"
CHECKS_LEFT = ("Build checks left for later. Until they are saved, Verrun can only read this repository and draft "
               "documents.")


def fitted(text, continuation="", *, paths=()):
    """Broken between words where the window is narrower. Redirected output keeps a sentence on one line.
    paths: the file names in the text. They get their colour last, because it would take room in the line."""
    if ui.terminal() and max(map(ui.visible_length, text.split("\n"))) > ui.width():
        text = ui.wrap(text, continuation)
    for name in paths:
        text = text.replace(name, ui.path(name))
    return text


def status(kind, title, detail):
    """The status line that ends init. Wrapped before its mark and title are styled."""
    line = fitted(f"{ui.BADGES[kind][0]} {title} · {detail}", "  ")
    return ui.badge(kind, title) + line[2 + len(title):]


def rows(choices):
    """Each answer with what it does, for right above the question. Wrapped before it is styled."""
    width = max(len(answer) for answer, _ in choices)
    lines = []
    for answer, effect in choices:
        text = ui.wrap(f"  {answer:<{width}}  {effect}", " " * (width + 4))
        lines.append("  " + ui.heading(answer) + text[2 + len(answer):])
    return "\n".join(lines)


def changed_meanwhile(shared, happened):
    """happened: created, changed or deleted, by someone else, since init read the settings it asked about."""
    return (f"{shared} was {happened} while init was running. "
            + ("It is not put back" if happened == "deleted" else "It is kept as it is now")
            + ", and the proposed build checks were not saved.")


def not_offered(shape):
    return (f"Not offered: {shape}. It cannot verify the repository, because it leaves out test reports that another "
            "build here requires.\n")


def checks_question(integration):
    return "Enable integration tests and save these build checks?" if integration else "Save these build checks?"


def checks_rows(shared, *, reading_only, unread=0):
    """reading_only: the repository already has the settings a no leaves it with.
    unread: the lines of the proposed file, where the reader has only seen its summary."""
    choices = [("y or yes", f"Save in {shared} for code tasks. No build starts now."),
               ("n, Enter", "Not now. Your reading-only setup stays as it is." if reading_only else
                "Not now. Saves a reading-only setup there instead, without build checks.")]
    if unread:
        choices.append(("v", f"View the whole file first, {unread} lines."))
    return rows(choices)


def can_run(setup_done, committed):
    """Saved permissions prove no sign-in, and init checks none: after setup it promises no more than what is saved."""
    if setup_done:
        return "Build checks and permissions are configured."
    return ("Verrun can run complete tasks in this repository once setup has checked your providers and saved your "
            "consents" + ("." if committed else ", and the repository has a first commit to start from."))


def cannot_run(decision):
    return "Verrun cannot run a complete task in this repository yet. " + (
        "It needs the build checks you left for later." if decision is Checks.LATER else
        "Build and test verification is not configured.")


def absent(documents):
    """The documents that are missing or empty, as the start of a sentence. documents: the state of each."""
    names = [name for name, state in documents.items() if state in {"missing", "empty"}]
    states = " or ".join(state for state in ("missing", "empty") if state in documents.values())
    return f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} {states}"


def documents_rows(documents, count):
    """count: how many documents the answer is about."""
    them, both = ("it", "it") if count == 1 else ("them", "both")
    return ui.wrap(f"{absent(documents)}. You can add {them} now or later:") + "\n" + rows([
        ("d", f"Let a model draft {both}. You approve the call first, and then the text."),
        ("w, Enter", f"Write {them} yourself, now or later. No model is called.")])


class SetupOffer(NamedTuple):
    """The setup question where init ends: what setup does there, what Enter does and what follows a no."""
    about: str
    default: bool
    enter: str
    declined: str
    following: str  # the command that fits after a no


def setup_offer(reading_only, needed):
    """needed: a consent is missing. After a no the command then ends with exit code 1, so that a chained command
    waits. Some terminals mark that as a failure, so the text names it."""
    unchanged = "Your saved setup is unchanged."
    if reading_only:
        return SetupOffer("Without build checks, setup only saves a provider, a model and your consents for drafts.",
                          False, "stop here", "Setup was not started. No task can run here yet, so init ends with exit "
                                              "code 1." if needed else unchanged, "init")
    if needed:
        return SetupOffer("Setup checks sign-in and asks for missing permissions. Enter here only opens setup. "
                          "No model is called.", True, "go to setup",
                          "Setup left for later. A task needs it first, so init ends with exit code 1.", "setup")
    return SetupOffer("Your consents are saved already. Setup can change them, your providers and your models.",
                      False, "finish", unchanged, "check")
