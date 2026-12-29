"""View a candidate in a diff viewer or an IDE worktree.

The workflow owns the edits. These copies are for inspection only.
"""
import shutil
import subprocess
import sys

from . import progress, ui, worktree
from .cli import cli
from .cli_inspect import describe, emit, look
from .core import Blocked, VerrunError, atomic_write, safe_path
from .display import VIEWERS
from .policy.candidate import deleted_files


def review_copies(flow):
    """Before and after copies of the files the candidate changes, for any tool that compares two folders.

    Read-only copies under the task's ignored local directory, rewritten on every call. The candidate is
    the edit set in the task state and an approval is bound to its hash, so editing a copy changes neither.
    """
    review = safe_path(flow.state.directory, "review")
    shutil.rmtree(review, ignore_errors=True)
    before, after = review / "before", review / "after"
    for folder in (before, after):
        folder.mkdir(parents=True, mode=0o700)
    deleted = deleted_files(flow.data)
    for name, content in sorted(flow.data["edits"].items()):
        source = safe_path(flow.root, name)
        if source.is_file():
            atomic_write(safe_path(before, name), source.read_bytes(), mode=0o400)
        if name not in deleted:
            atomic_write(safe_path(after, name), content.encode(), mode=0o400)
    return before, after


def sync(flow, screen, *, always=False, announce=True):
    """Write the candidate into the task's IDE worktree when the owner has asked for one.

    A view for the owner's editor. It never stops a task: whatever goes wrong here is said once and the
    run continues, because the candidate, its build checks and its approvals do not depend on it.
    """
    wanted = always or (screen is not None and screen.options["worktree"] == "on")
    if not wanted or "baseline" not in flow.data or not (always or flow.has_approval("baseline")):
        return None

    def say(message):
        if getattr(flow, "worktree_said", None) != message:
            flow.worktree_said = message
            progress.say(f"[VERRUN] IDE worktree · {message}")

    try:
        shown = worktree.sync(flow.root, flow.state.directory, flow.task["id"], flow.data["baseline"],
                              flow.data["edits"], flow.cfg["quality"]["build_directories"], deleted_files(flow.data))
    except Exception as error:  # whatever it is, the view is not worth a stopped run
        detail = getattr(error, "stderr", None)
        known = isinstance(error, (VerrunError, OSError, subprocess.SubprocessError))
        say("not updated: " + (detail.decode(errors="replace").strip() if detail else
                               str(error) if known else f"{type(error).__name__}: {error}"))
        return None
    if shown["moved"]:
        say(f"not updated: {shown['moved']}")
    elif shown["outdated"]:
        say(f"still shows the previous baseline, because these files were changed there: "
            f"{', '.join(shown['foreign'])}. Restore or move them, or delete the folder, and it is written again.")
    elif shown["foreign"]:
        say(f"left as they were changed there, and not part of the candidate: {', '.join(shown['foreign'])}")
    if shown["created"] and announce:
        say(f"{shown['path']}\n  Open that folder in your IDE. Its local changes are the candidate, "
            "updated after each stage.")
    return shown


def current(shown):
    """Whether the worktree was written from the candidate just now, so that its local changes can stand for it."""
    return bool(shown) and not (shown["outdated"] or shown["moved"])


def review(flow, screen, found, viewer=None, shown=None):
    """Show the candidate where the owner prefers to read it. Nothing is applied anywhere.

    shown is the task's IDE worktree as sync() left it, from a caller that holds the task lock.
    """
    project = viewer is None and screen.options["worktree"] == "on"
    viewer = viewer or screen.options["diff_viewer"]
    if viewer == "terminal":
        screen.diff(found["diff"])
        return
    if project and viewer in {"intellij", "vscode"} and current(shown):
        print(f"Opened the task's worktree in {VIEWERS[viewer]}:" if screen.open_project(viewer, shown["path"])
              else f"Could not start {VIEWERS[viewer]}. Open this folder yourself:")
        print(f"  {shown['path']}\nIts local changes are the candidate. Editing there changes nothing: the "
              "candidate, its checks and your working tree stay as they are.", flush=True)
        return
    before, after = review_copies(flow)
    if viewer == "manual":
        print("Compare these two folders in the tool you prefer:")
    elif screen.open_viewer(viewer, before, after, sorted(flow.data["edits"])):
        print(f"Opened the candidate in {VIEWERS[viewer]}:")
    else:
        from . import views
        print(f"Could not start {VIEWERS[viewer]}. Compare these two folders yourself, or read the diff here "
              f"with {views.command(flow, 'diff')}:")
    print(f"  before  {before.relative_to(flow.root).as_posix()}\n  after   {after.relative_to(flow.root).as_posix()}")
    print("They are read-only copies of the changed files. Editing them changes nothing: the candidate, its "
          "checks and your working tree stay as they are.", flush=True)


def diff(flow, screen, args):
    """Show the candidate's changes. Nothing is applied and the working tree is not touched."""
    from . import views

    attention = look(flow)
    found = views.candidate(flow)
    files = views.changes(found["diff"]) if found else []
    if args.json:
        emit({"id": flow.task["id"], "verified": bool(found and found["verified"]), "files": files,
              "diff": found["diff"] if found else "", "attention": attention})
        return 0
    if not found:
        print(f"{flow.task['id']} has no candidate changes yet.")
        if not screen.rich():
            return 0
        describe(flow, attention=attention)
        return 0
    summary = [f"{flow.task['id']} · candidate, " + ("verified by the build checks" if found["verified"]
                                                    else "in progress and not verified yet"),
               *("  " + line for line in views.changes_text(files, colour=ui.enabled()))]
    overview = ui.panel("\n".join(summary), "Changes")
    if args.stat:
        print(overview)
        return 0
    if args.open or args.viewer:
        print(overview + "\n", flush=True)
        shown = None
        if not args.viewer and screen.options["worktree"] == "on":
            try:
                flow.state.command = "diff"
                with flow.state.lock():
                    shown = sync(flow, screen)
            except Blocked:
                progress.say("[VERRUN] IDE worktree · left as it is: a run owns this task and keeps it up to date")
        review(flow, screen, found, args.viewer, shown)
        return 0
    if not screen.rich():
        # Redirected or piped: exactly the patch, so it can go straight into a file or git apply --check.
        screen.write(found["diff"])
        return 0
    print(overview + "\n", flush=True)
    screen.diff(found["diff"], side_by_side=args.side_by_side)
    if attention:
        print(f"\nNote: {views.stopped_reason(flow.data, attention)}.")
    print("\nNothing was applied. Your working tree is unchanged.")
    return 0


def worktree_command(flow, screen, args):
    """Show, update, open or remove the task's IDE worktree. The candidate and its approvals are not touched."""
    from . import views

    key = flow.task["id"]
    try:
        if args.remove:
            kept = worktree.remove(flow.root, flow.state.directory, key, flow.cfg["quality"]["build_directories"])
            if kept:
                print("\n".join([f"Kept {worktree.location(flow.root, key)}.",
                                 "Verrun did not write these, so it does not delete them:",
                                 *("  " + name for name in kept),
                                 "Move or restore them, then run the command again."]))
                return 1
            print(f"{key} has no IDE worktree now. The candidate and its approvals are unchanged.")
            return 0
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"[VERRUN] IDE worktree · not removed: {error}", file=sys.stderr)
        return 1
    if "baseline" not in flow.data:
        print(f"{key} has no approved starting point yet, so there is nothing to show.")
        return 1
    shown = sync(flow, screen, always=True, announce=False)
    if not shown:
        print(f"Nothing was created. {views.command(flow, 'status')} shows whether the task needs a new "
              "baseline first.")
        return 1
    files = len(flow.data["edits"]) - len([name for name in shown["foreign"] if name in flow.data["edits"]])
    print(f"{key} · IDE worktree" + (", created now" if shown["created"] else "") + f"\n  {ui.path(shown['path'])}")
    if current(shown):
        print(f"  Its local changes are the candidate: {files} file(s). The candidate itself is in the task "
              "state; nothing is read back from this folder.")
    viewer = screen.options["diff_viewer"]
    if args.open and viewer in {"intellij", "vscode"}:
        print(f"Opened it in {VIEWERS[viewer]}." if screen.open_project(viewer, shown["path"])
              else f"Could not start {VIEWERS[viewer]}. Open the folder yourself.")
    elif args.open:
        print(f"Open the folder in your editor, or choose one with {cli()} config diff-viewer intellij|vscode.")
    head = worktree.proposal_head(shown["path"], flow.data["baseline"]["commit"]) if shown["moved"] else None
    print("\n".join(views.worktree_lines(flow, shown["path"], head)))
    print(f"Remove it with {views.command(flow, 'worktree', '--remove')}")
    return 0
