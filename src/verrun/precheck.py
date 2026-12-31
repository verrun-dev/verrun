"""Before a task spends its first model call: do the project's own checks pass on the source as it is?

The refiner consumes a model call, even when only reading. Keep it behind a verified baseline or
one fresh run. A cold build can fail or the tree can change before its snapshot is fit for refinement.
Neither the record nor the cache replaces a GREEN, a RED or an approval.
"""
import subprocess
import time

from . import check, precheck_cache, readiness, setup_check
from .cli import cli
from .core import VerrunError, enumerate_source, git_read

DOCUMENTATION = ("docs", "documentation")  # the kind is called docs
EMPTY_GROUP = ("no report matched", "the reports ran no test")


def wanted(cfg, task):
    """Only a project that configures checks, and not a documentation task, is checked."""
    return bool(cfg["quality"].get("checks")) and task.get("kind") not in DOCUMENTATION


def trusted(answer, root, cfg, local, cache, quality, task_id):
    """Verify the same build permission before probing tools, even if the build can be reused."""
    if answer[0] != "current" or answer[1].get("passed") is not True or not answer[1].get("precheck"):
        return False
    if quality is not None:
        check.validate_permit(quality, root, cfg, task_id, "probe")
        check.validate_permit(quality, root, cfg, task_id, "check")
        if quality.execution.isolated:
            return False
    else:
        quality = check.Quality(cfg, cache)
    return precheck_cache.restored(root, cfg, local, quality, answer[1])


def uncommitted_note(root, cfg):
    """One line, only as information: uncommitted or untracked workspace files that differ from HEAD."""
    from . import delivery
    blockers = delivery.readiness(root, cfg)["blockers"]
    if not blockers or not blockers.get("files"):
        return None
    changed = blockers["files"]
    return (f"Note: {len(changed)} source files differ from the last commit (first: {changed[0]}). "
            "The task builds on them, and verrun commit will ask you about them.")


def empty_group(found):
    return any((group.get("problem") or "").startswith(EMPTY_GROUP) for item in found["checks"]
               for group in item.get("groups", ()))


def docker_failure(found):
    # A missing report or an unavailable JDK alone does not establish a Docker failure.
    return any(item.get("integration_status") == "ENVIRONMENT_FAILURE" for item in found["checks"])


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


def setup_problems(root, cfg, quality=None):
    """What the configured commands lack on this machine or in this repository, found without a build.

    The gate says it when the checks fail, and does not stop a task on it alone. Checks that run in a sandbox
    have a command path of their own, so the programs and JDKs of this shell say nothing about them."""
    try:
        names, _ = enumerate_source(root, cfg)
        if quality is not None and getattr(getattr(quality, "execution", None), "isolated", False):
            return setup_check.problems(root, cfg, names, which=lambda program: program, runtimes=lambda *_: {
                version: True for version in cfg["quality"].get("java_versions", [])})
        return setup_check.problems(root, cfg, names)
    except (VerrunError, OSError, subprocess.SubprocessError):
        return []  # an explanation that cannot be given never hides the failure it would explain


def gate(root, cfg, local, cache, task, task_id, say, announce=None, *, quality=None):
    """True to go on to the refiner. False after saying why not: the task stays registered and unrefined.

    announce is one line said only when a check really runs, never when a trusted record is used."""
    if not wanted(cfg, task):
        return True
    started = time.monotonic()
    answer = readiness.read(root, cfg, local)
    if trusted(answer, root, cfg, local, cache, quality, task_id):
        say(f"[CHECK] Baseline cache hit · same source, tools and policy · {time.monotonic() - started:.1f} s")
        return True
    if answer[0] in ("current", "stale") and answer[1].get("passed") is True:
        say("[CHECK] Baseline changed or evidence incomplete · rechecking the working tree")
    if announce:
        say(announce)
    options = {"quality": quality, "task_id": task_id} if quality is not None else {}
    found = check.run(root, cfg, local, cache, quiet=True, **options)
    if found["passed"]:
        say(f"[CHECK] Project checks pass on the source · {round(found['seconds'])} s · no model was called yet")
        return True
    from .features import journal
    docker = docker_failure(found)
    managed = journal.precheck_failed(root, task_id, "docker" if docker else "source")
    if docker:
        advice = ["Check that Docker is running and accessible to Testcontainers before retrying."]
    elif managed:
        advice = ["Inspect the failed check in the private checkout before continuing the saved plan."]
    else:
        next_step = f"{cli()} init --review-checks" if empty_group(found) else f"{cli()} check"
        advice = [f"Next: {next_step}", f"To work on the failure itself: {cli()} refine {task_id} --no-check"]
    note = "No model was called for this part in this attempt." if managed else "No model was called."
    # A check that cannot start says little. What this machine or repository lacks is known without a build.
    say("\n".join([*failed_lines(found), *setup_check.described(setup_problems(root, cfg, quality)), "",
                   f"[VERRUN] BLOCKED · The project's checks fail before this change. {note}",
                   *advice]))
    return False


def isolated_start(flow, local, say):
    """Check the offline tools and build once per permitted task, never from a host readiness record."""
    from .core import safe_path
    quality = flow.quality
    executor = quality.execution
    if executor.java_checked:
        return True
    task_id = flow.task["id"]
    quality.runtimes(flow.root, flow.cfg["quality"]["java_versions"])
    if wanted(flow.cfg, flow.task):
        say("[CHECK] Verifying the isolated build and offline dependencies before model calls")
        directory = safe_path(local, f"{task_id}/isolated")
        found = check.run(flow.root, flow.cfg, directory, executor.cache, quiet=True,
                          quality=quality, task_id=task_id)
        if not found["passed"]:
            from .features import journal
            docker = docker_failure(found)
            managed = journal.precheck_failed(flow.root, task_id, "isolated_docker" if docker else "isolated")
            if docker:
                detail = ("Docker or Testcontainers is unavailable inside the sandbox. "
                          "A passing host check does not establish sandbox access.")
                if managed:
                    detail += (" In a trusted interactive project without an offline tool selection, "
                               "Verrun can request local build permission for each part.")
            else:
                detail = "Check the tool directory and dependencies."
            note = "No model was called for this part in this attempt." if managed else "No model was called."
            say("\n".join([*failed_lines(found), f"[VERRUN] Offline build failed. {detail} {note}"]))
            return False
    executor.java_checked = True
    return True
