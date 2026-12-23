"""Whether a verified local commit can be made from this working tree: ready, blocked or unknown.

One answer for suggest, new, resume and the note before a check. It is asked before a model call is spent, so
that a task the owner wants committed does not run into a working tree the commit cannot be made from. It reads
Git and the source files and changes nothing: no file is staged, stashed, restored or committed here.

The answer is advice for the start of a task. Whether the approved candidate becomes a commit is still decided
by commit.available when that commit is made.
"""
import shlex
import subprocess

from . import commit
from .core import VerrunError, enumerate_source, identity

READY, BLOCKED, UNKNOWN = "ready", "blocked", "unknown"
SETUP_FILES = ("AGENTS.md", "README.md", ".gitignore")  # with everything under .verrun/: what verrun init writes


def ref_exists(root, ref):
    """Only a quiet lookup's ordinary miss is evidence of an absent ref."""
    result = commit.git(root, "rev-parse", "--verify", "--quiet", ref, check=False)
    if result.returncode not in (0, 1):
        raise VerrunError("Git could not read the repository")
    return result.returncode == 0


def readiness(root, cfg, task_id=None):
    """The state, with the blocking files or Git state when blocked and the reason when unknown.

    blocked names the source files that the last commit does not hold in that form, a task branch that already
    exists, or a repository with no commit yet. unknown means the check itself could not be made, because Git
    or a source file could not be read: it names no file, it is never read as ready, and it never authorizes a
    commit.
    """
    try:
        if not ref_exists(root, "HEAD^{commit}"):
            # No commit yet is a known state when this is a repository at all, and unknown otherwise.
            commit.git(root, "rev-parse", "--git-dir")
            names, _ = enumerate_source(root, cfg)
            blockers = {"unborn_head": True, "files": sorted(names), "branch_conflict": None}
            return {"state": BLOCKED, "blockers": blockers, "reason": None, "commit": None, "fingerprint": None}
        base = identity(root, cfg)
        changed = commit.uncommitted(root, cfg, base)
        conflict = None
        if task_id:
            name = commit.branch(task_id)
            if ref_exists(root, f"refs/heads/{name}"):
                conflict = name
    except (VerrunError, OSError, ValueError, subprocess.SubprocessError) as error:
        reason = " ".join(str(error).split())[:200] or type(error).__name__
        if isinstance(error, subprocess.SubprocessError):
            reason = "Git could not read the repository"  # its own message holds the whole command line
        return {"state": UNKNOWN, "blockers": None, "reason": reason, "commit": None, "fingerprint": None}
    blockers = ({"unborn_head": False, "files": changed, "branch_conflict": conflict}
                if changed or conflict else None)
    return {"state": BLOCKED if blockers else READY, "blockers": blockers, "reason": None,
            "commit": base["commit"], "fingerprint": base["fingerprint"]}


def setup_only(files):
    """True when every one of these files is one verrun init writes, so that committing them is committing the
    project's setup and nothing of the owner's work in progress."""
    return bool(files) and all(name in SETUP_FILES or name.startswith(".verrun/") for name in files)


def commit_command(files):
    """Shell command that stages and commits only the blocking workspace files, leaving other staged files
    untouched. The message says what the files are only when that is known: project setup when every file is one
    init writes, and otherwise a neutral line the owner is expected to replace."""
    quoted = " ".join(shlex.quote(path) for path in files)
    message = "chore: Commit project setup" if setup_only(files) else "chore: Commit local changes"
    return (f"git --literal-pathspecs add -A -- {quoted} && "
            f'git --literal-pathspecs commit -m "{message}" --only -- {quoted}')


def advice(files):
    """What the owner can do about blocking files, as lines. Verrun does none of it."""
    if setup_only(files):
        return ["To commit setup first (leaves unrelated staged files untouched):", f"  {commit_command(files)}"]
    quoted = " ".join(shlex.quote(path) for path in files)
    return ["These files differ from the last commit. Verrun does not stage, stash, restore or commit them.",
            "To see what differs:",
            f"  git --literal-pathspecs status --short -- {quoted}",
            "If they are finished work, commit exactly them with a message of your own "
            "(leaves unrelated staged files untouched):",
            f"  {commit_command(files)}",
            "If they are unfinished, restore or finish them yourself, or deliver this task as a patch."]
