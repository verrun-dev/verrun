"""Before a task spends its first model call: do the project's own checks pass on the source as it is?

The answer comes from the record verrun check keeps (readiness.py) when that record is of this exact source and
setup and passed, and from one run of the checks otherwise. A failure here is the project's, not the writer's, so no model is asked. The
record never replaces a GREEN, a RED or an approval, and a failed record is never trusted without a new run.
"""
import subprocess

from . import check, readiness
from .cli import cli
from .core import VerrunError, git_read

DOCUMENTATION = ("docs", "documentation")  # the kind is called docs
EMPTY_GROUP = ("no report matched", "the reports ran no test")


def wanted(cfg, task):
    """Only a project that configures checks, and not a documentation task, is checked."""
    return bool(cfg["quality"].get("checks")) and task.get("kind") not in DOCUMENTATION


def trusted(answer):
    """Only a current record that passed: a stale record is of another source or setup, so it means a run."""
    return answer[0] == "current" and bool(answer[1]["passed"])


def uncommitted_note(root, cfg):
    """One line, only as information: tracked source files that differ from the last commit."""
    try:
        names = git_read(root, "diff", "--name-only", "HEAD", "--").decode().splitlines()
    except (subprocess.SubprocessError, OSError, VerrunError):
        return None
    extensions = tuple(cfg["classification"]["source_extensions"])
    changed = [name for name in names if name.endswith(extensions)]
    if not changed:
        return None
    return (f"Note: {len(changed)} source files differ from the last commit (first: {changed[0]}). "
            "The task builds on them, and verrun commit will ask you about them.")


def empty_group(found):
    return any((group.get("problem") or "").startswith(EMPTY_GROUP) for item in found["checks"]
               for group in item.get("groups", ()))


def failed_lines(found):
    lines = []
    if found["source_problem"]:
        lines.append("  NOT USABLE · " + found["source_problem"])
    for item in found["checks"]:
        if not item["passed"]:
            lines += check.check_lines(item)
    if found["stopped"]:
        lines.append(f"  stopped: {found['stopped']}")
    return lines


def gate(root, cfg, local, cache, task, task_id, say, announce=None, *, quality=None):
    """True to go on to the refiner. False after saying why not: the task stays registered and unrefined.

    announce is one line said only when a check really runs, never when a trusted record is used."""
    if not wanted(cfg, task):
        return True
    if trusted(readiness.read(root, cfg, local)):
        return True
    if announce:
        say(announce)
    options = {"quality": quality, "task_id": task_id} if quality is not None else {}
    found = check.run(root, cfg, local, cache, quiet=True, **options)
    if found["passed"]:
        say(f"[CHECK] Project checks pass on the source · {round(found['seconds'])} s · no model was called yet")
        return True
    next_step = f"{cli()} init --review-checks" if empty_group(found) else f"{cli()} check"
    say("\n".join([*failed_lines(found), "",
                   "[VERRUN] BLOCKED · The project's checks fail before this change. No model was called.",
                   f"Next: {next_step}",
                   f"To work on the failure itself: {cli()} refine {task_id} --no-check"]))
    return False
