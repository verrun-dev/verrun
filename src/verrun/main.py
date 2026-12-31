"""The verrun command."""

import contextlib
import sys

if sys.version_info < (3, 11):
    sys.exit(f"Verrun needs Python 3.11 or newer. This is Python {sys.version.split()[0]}, the first python3 "
             "on your PATH. Install a newer one (on macOS: brew install python@3.13) and put it first on PATH.")

from .commands import AUTO_HELP, DEFAULT_BUDGET, build_parser
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import termios
import tomllib
from uuid import uuid4

from . import (budget_hint, check, commit, initialize, precheck, progress, readiness, review_checks, ui, use_case,
               use_case_editor, worktree, reverify)
from . import cli_inspect, cli_worktree, controller, lesson_review, live_status
from . import criteria, delivery, plan_scope, scope_requests
from .delivery import verified_delivery
from .policy import approval_points
from .source_requirements import SourceRequired
from .build_execution import BuildPermit, IsolatedExecution, setup_digest
from .cli import INSTALLED, cli, started_as, use
from .cli_commands import approval_rules, automatic_run, batch_queue, task_stops
from .cli_commands.approval_rules import PERSON_RISKS, calls_ahead
from .cli_commands.automatic_run import (AUTO_STOPS, AutomaticRun, SUBSCRIPTION_REASON, affirmative,
                                         can_confirm_interruption, claude_note, claude_reason,
                                         claude_unauthorized, correction_question, crash_question,
                                         extra_calls_heading, model_question, permissions, revision_question)
from .cli_commands.task_stops import limit_reached, sign_in_required, signed_out, step_name
from .cli_inspect import compare_commit, describe, emit, look, report, show
from .cli_worktree import current, diff, review, review_copies, worktree_command
from .core import (Blocked, VerrunError, INTERRUPTED, State, identity, load_config, now, profile,
                   require, safe_path, sha, write_json)
from .display import Display, VIEWERS
from .intake import KINDS, duplicate_part, load_tasks, register, registration_match
from .onboarding import configure, doctor_text, ready, setup, show_models, survey
from .providers import NAMES, ProcessFailure, Providers, SignInRequired
from .quality import Quality
from .call_budget import LimitReached, Unauthorized


ROOT = Path(__file__).resolve().parents[2]  # a source checkout's top; of no interest once installed


def __getattr__(name):
    """Keep the public CLI aliases available without loading the write path for local reports."""
    if name == "Workflow":
        from .workflow import Workflow
        return Workflow
    if name == "views":
        from . import views
        return views
    if name == "suggest":
        from . import suggest
        return suggest
    if name == "SCOPE_REVIEW_FILES":
        from .workflow import SCOPE_REVIEW_FILES
        return SCOPE_REVIEW_FILES
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _new_workflow(root, cfg, task, state, providers, quality):
    # Resolve the public constructor at first use, respecting an injected main.Workflow.
    factory = sys.modules[__name__].Workflow
    return factory(root, cfg, task, state, providers, quality)


def terminal_answer(question, tty="/dev/tty"):
    """The line the owner types at the controlling terminal after the question is shown.

    Nothing else can answer: not standard input, not an agent, not a script. Keys pressed before the
    question appeared are discarded, so the answer is always a response to what is on the screen.
    """
    try:
        with open(tty, "r") as tty_input, open(tty, "w") as tty_output:
            if not tty_input.isatty():
                raise Blocked("Approval requires a human terminal")
            termios.tcflush(tty_input.fileno(), termios.TCIFLUSH)
            tty_output.write(ui.terminal_prompt(question))
            tty_output.flush()
            return tty_input.readline()
    except (OSError, termios.error) as error:
        raise Blocked("Approval requires a human terminal; use approve from Terminal, Warp or IntelliJ") from error


def terminal_confirm(kind, binding, summary=None, commit=None):
    """Ask the owner to approve. An approval records a decision; it never applies a change to the working tree.

    With commit, the branch a local commit can be made on, one more answer approves and asks for that commit.
    It is returned as "commit", which approves like any yes.
    """
    text = summary or f"Approve {kind} for this exact identity?\n{json.dumps(binding, indent=2)}"
    offer = f"c approves and commits it locally on {commit}, " if commit else ""
    question = f"? Approve? y or yes approves, {offer}Enter or n declines: "
    answer = terminal_answer(f"\n{ui.panel(text, 'Approval', rules_only=True)}\n\n{question}")
    return "commit" if commit and answer.strip().lower() in {"c", "commit"} else affirmative(answer)


def at_terminal():
    """Whether there is an owner to ask: both ends of this command are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def interactive_enabled(cfg, args):
    choice = getattr(args, "interactive", None)
    return cfg["verrun"].get("interactive", True) if choice is None else choice


CHECK_BY_DEFAULT = "[CHECK] Checking the project before the first model call. --no-check skips it."


def stream_is_terminal(stream):
    """Whether this stream's own file descriptor is a terminal. A stream with no usable fileno is not one."""
    try:
        return os.isatty(stream.fileno())
    except (AttributeError, OSError, ValueError, TypeError):  # StringIO and fake streams
        return False


def both_streams_terminal():
    """Read at call time, so a replaced sys.stdin or sys.stdout is what counts."""
    return stream_is_terminal(sys.stdin) and stream_is_terminal(sys.stdout)


def model_block(heading, calls):
    from . import views
    return automatic_run.model_block(heading, views.calls_text(calls))


def model_confirm(text, kind, count=1, *, task_id=None, purpose=None):
    """Ask the owner whether the model calls just shown may start. kind: "start" for the first call of a
    new task, "extra" for calls beyond the approved number, "authorize" for the Claude account alone.
    Only the terminal answers, and Enter means no."""
    prompt = model_question(kind, count, task_id=task_id, purpose=purpose)
    return affirmative(terminal_answer(f"\n{ui.panel(text, 'Model calls')}\n\n{prompt}"))


@dataclass
class Auto(AutomaticRun):
    """CLI boundary binding terminal I/O and patch points onto AutomaticRun."""

    batch_part: dict | None = None
    feature_resume: str | None = None  # original checkout, without private order pins or permission flags

    def allow_builds(self, flow):
        from . import views
        from .features import journal

        def ask(question):
            journal.activity(flow, "BUILD_PERMISSION")
            return terminal_answer(question)

        allowed = super().allow_builds(
            flow, ask=ask, at_terminal=at_terminal, say=progress.say,
            shared_path=ui.path(initialize.SHARED), run_id_factory=lambda: uuid4().hex,
            resume_command=lambda: self.feature_resume or views.command(flow, "resume", *self.flags()),
        )
        if allowed:
            journal.activity(flow, "BUILD_PERMITTED")
        return allowed

    def extend_budget(self, flow, extra, *, reason=None):
        return super().extend_budget(flow, extra, ask=terminal_answer, at_terminal=at_terminal, reason=reason)

    def more(self, flow):
        return super().more(flow, extend=self.extend_budget, say=progress.say)


def confirm_revision(number, reviews):
    return affirmative(terminal_answer(revision_question(number, reviews)))


def confirm_crash(crashes):
    return affirmative(terminal_answer(crash_question(crashes)))


def confirm_correction(review):
    return affirmative(terminal_answer(correction_question(review)))


def ask_for_more(flow):
    """The owner's answer to model calls beyond the number approved with the scope."""
    def ask(calls, reason, approved):
        heading = extra_calls_heading(flow.task["id"], len(calls), reason, approved)
        purpose = budget_hint.round_purpose(calls)

        def confirm():
            return model_confirm(model_block(heading, calls), "extra", len(calls),
                                 task_id=flow.task["id"], purpose=purpose)

        return automatic_run.confirm_extra_batch(flow, calls, confirm=confirm)
    return ask


def setup_required(reason, then):
    """No model call starts without the project's consent: which one is missing, and the two commands that go on."""
    _setup[:] = [(reason, then)]  # the stop block of this command says the same
    progress.say("\n".join(["", "[VERRUN] Verrun setup required", "", reason, ""]))
    print("\n".join([ui.heading("Run:"), ui.next_command(f"{cli()} setup"), "",
                     ui.heading("Then:"), ui.next_command(then), "", "No model call was started."]))


def authorize_claude(flow, roles):
    """The owner's yes, at the terminal, to this Claude account for this one command.

    The same authorization as --authorize-claude, given after the roles Claude runs were shown. Without a
    terminal there is nobody to ask, so the answer is no and the flag is the only way.
    """
    try:
        allowed = model_confirm("[MODEL] " + claude_note(roles, also=""), "authorize")
    except Blocked:
        allowed = False
    if allowed:
        flow.providers.claude = True
    return allowed


def mirror(flow, screen, *, offer=False, always=False, announce=True):
    """Refresh the IDE copy and offer to open a newly created one at the terminal."""
    shown = cli_worktree.sync(flow, screen, always=always, announce=announce)
    if shown and shown["created"] and announce:
        viewer = screen.options["diff_viewer"] if screen else None
        if offer and viewer in {"intellij", "vscode"}:
            try:
                if affirmative(terminal_answer(f"\nOpen it in {VIEWERS[viewer]} now? y or yes opens it, "
                                               "Enter or n skips: ")):
                    screen.open_project(viewer, shown["path"])
            except Blocked:
                pass  # No terminal to ask at. The folder is named above.
    return shown


def offer_review(flow, screen):
    """Before the final approval: offer the verified candidate in the owner's preferred viewer."""
    from . import views
    found = views.candidate(flow)
    if not (screen and found and found["verified"]):
        return
    shown = mirror(flow, screen)
    if shown and shown["moved"]:
        print(f"\nThe IDE worktree does not show this candidate: {shown['moved']}\n"
              "You approve the candidate in the task state; the worktree is not part of it.", flush=True)
    elif shown and (shown["foreign"] or shown["outdated"]):
        print(f"\nThe IDE worktree differs from this candidate in: {', '.join(shown['foreign'])}. "
              "You approve the candidate; those files are not part of it.", flush=True)
    elif shown:
        print(f"\nThe IDE worktree shows exactly this candidate: {shown['path']}", flush=True)
    viewer = screen.options["diff_viewer"]
    place = "here" if viewer == "terminal" else f"in {VIEWERS[viewer]}"
    try:
        if viewer == "manual" or affirmative(terminal_answer(
                f"\nLook at the candidate's changes {place} before you decide? y or yes shows them, "
                "Enter or n skips: ")):
            review(flow, screen, found, shown=shown)
    except Blocked:
        return  # No terminal to ask at: the approval itself will say so.


def offer_plan(flow, screen):
    """Before the plan approval: offer to show the plan where the owner is asked, as the candidate is offered
    before the final approval. Without it, reading the plan means declining, `show --plan` and `resume`."""
    if not screen or "plan" not in flow.data:
        return
    try:
        if affirmative(terminal_answer("\nRead the plan here before you decide? y or yes shows it, "
                                       "Enter or n skips: ")):
            plan = flow.read_artifact(flow.data["plan"])
            print(flush=True)
            screen.markdown(plan)
    except Blocked:
        return  # No terminal to ask at, or a plan that cannot be read: the approval itself will say so.


def commit_offer(flow):
    """The branch a local commit can be offered on with the final approval, or None with the reason printed."""
    if flow.data.get("patch_delivery"):
        return None
    try:
        if commit.available(flow) is None:
            return commit.branch(flow.task["id"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        progress.say(f"[VERRUN] No local commit is offered: {error}")
    return None


def not_committed(flow):
    """The last line of a command in which the final approval was given without a commit."""
    from . import views
    if getattr(flow, "uncommitted", False):
        info = views.delivery_lookup(flow)
        if info and info["state"] == "patch":
            text, cmds = commit.patch_next_step(info)
            progress.say(f"[VERRUN] {flow.task['id']} is approved as a patch. {text} Next: {cmds[0]}")
            return
        progress.say(f"[VERRUN] {flow.task['id']} is approved but not committed. "
                     f"Commit it with: {views.command(flow, 'commit')}")


def nothing_committed(flow):
    from . import views
    return f"[VERRUN] Nothing was committed. Commit it with: {views.command(flow, 'commit')}"


RECHECKS = 5  # times the owner can ask for the delivery check again before the command stops


def delivery_stop_lines(flow, found):
    """Why no verified local commit can be made now, as the lines shown at the stop."""
    name = commit.branch(flow.task["id"])
    if found["state"] == delivery.UNKNOWN:
        return [f"[VERRUN] Could not check whether a verified local commit on {name} is possible: {found['reason']}.",
                "  The working tree is not treated as clean. Nothing was staged, stashed or committed."]
    blockers = found["blockers"]
    files = blockers.get("files") or []
    lines = [f"[VERRUN] Cannot create a verified local commit on {name}: "
             f"{commit.blocker_summary(blockers, limit=None)}."]
    if blockers.get("unborn_head"):
        return [*lines, "  A task starts from a commit. Make the first commit of this repository yourself, then run again."]
    if files:
        lines += ["  Blocking files:", *(f"    {path}" for path in files),
                  *("  " + line for line in delivery.advice(files))]
    return lines


EARLY_STOPS = "delivery-stops.json"  # in the task's local directory: stops of a task with no saved state yet


def early_stops(flow):
    """The stops kept beside a task that had no saved state when they happened."""
    try:
        found = json.loads((flow.state.directory / EARLY_STOPS).read_text())
    except (OSError, ValueError):
        return []
    return [stop for stop in found if isinstance(stop, dict)] if isinstance(found, list) else []


def record_delivery_stop(flow, stop):
    """Return whether a delivery question still applies. Never hold the lock across that question."""
    with flow.state.lock():
        current = State(flow.state.directory, flow.task)
        if flow.data["stage"] == "REFINED":
            # A changed source can block both delivery and the task itself. Invalidate the old
            # approval first, just as the locked run does when delivery is possible.
            if current.data["stage"] != "REFINED":
                progress.say(f"[VERRUN] {flow.task['id']} changed during startup. Review it before continuing.")
                return False
            fresh = _new_workflow(flow.root, flow.cfg, flow.task, current, flow.providers, flow.quality)
            try:
                fresh.prepare()
            except (Blocked, FileNotFoundError) as error:
                describe(fresh, attention=str(error))
                return False
        if current.file.exists():
            current.data.setdefault("delivery_stops", early_stops(flow)).append(stop)
            current.save()
        else:
            write_json(current.directory / EARLY_STOPS, [*early_stops(flow), stop])
        return True


def check_commit_at_startup(flow, root, cfg, auto):
    """Detect blocked local commits before the first model call in --auto runs.

    Returns True to continue, False to stop cleanly with zero model calls spent. At a terminal the owner can
    have the check made again after fixing a file, or choose a verified patch, without a new command. A state
    that could not be read never continues to a commit.
    """
    from . import views
    if not auto or flow.data.get("patch_delivery"):
        return True
    stops = 0
    while True:
        found = delivery.readiness(root, cfg, flow.task["id"])
        if found["state"] == delivery.READY:
            if stops:
                progress.say("[VERRUN] A verified local commit is possible now. Continuing.")
            return True
        stops += 1
        stop = {"at": now(), "phase": "startup", "state": found["state"],
                "files": len((found["blockers"] or {}).get("files") or [])}
        if not record_delivery_stop(flow, stop):
            return False
        print("\n".join(delivery_stop_lines(flow, found)), flush=True)
        if not (auto.person and at_terminal()) or stops > RECHECKS:
            break
        # A patch is the difference from a commit: a repository without one has nothing to offer it against.
        blocked = (found["state"] == delivery.BLOCKED and not found["blockers"].get("unborn_head")
                   and not getattr(auto, "batch_part", None))
        choices = "r checks again"
        if blocked:
            choices += ", p continues with a verified patch (.diff) instead of a local branch commit"
        question = f"\n{choices}, Enter stops: "
        try:
            answer = terminal_answer(question).strip().lower()
            if answer in {"y", "yes"}:
                # A yes cannot choose a delivery method. Offer the same choices once more.
                patch = ", p for a verified patch" if blocked else ""
                print(f"  Choose r to check again{patch} or press Enter to stop.", flush=True)
                answer = terminal_answer(question).strip().lower()
        except Blocked:
            answer = ""
        if answer in {"r", "recheck"}:
            continue
        if blocked and answer in {"p", "patch"}:
            auto.patch_delivery = True
            progress.say("[VERRUN] Continuing with verified patch delivery (no branch commit will be created).")
            return True
        break
    resume = auto.feature_resume or views.command(flow, "resume", *auto.flags())
    print(f"  No model was called. When the files are in order, run: {resume}", flush=True)
    return False


def commit_command(flow, first=None, *, approved=False, chained=False):
    """Put the approved candidate on a branch of its own as one commit. Nothing is merged, pushed or applied.

    approved: the owner asked for the commit in the answer that approved the candidate, so that was the
    confirmation. A commit that cannot be made then leaves the approval as it is.
    """
    from . import views
    key = flow.task["id"]
    try:
        planned = commit.plan(flow, first)
        from .workflow_steps.owner_evidence import commit_note
        commit_note(flow, planned)
        made = planned["existing"]
        if made:
            print(f"{key} is already committed: {made[:10]} on {planned['branch']}. Nothing was created.")
        else:
            print("\n".join([f"{key} · the approved candidate as one local commit",
                             f"  Branch    {planned['branch']}, new, from the approved baseline {planned['base'][:10]}",
                             f"  Files     {', '.join(map(ui.path, planned['files']))}",
                             f"  Message   {planned['message'].splitlines()[0]}"]), flush=True)
            confirmed = approved
            if not approved:
                try:
                    confirmed = affirmative(terminal_answer(
                        "\nYour working tree, your index and the branch you are on are not touched.\n"
                        "Create this branch and commit? y or yes creates it, Enter or n declines: "))
                except KeyboardInterrupt:
                    if not chained:
                        progress.say("\n" + nothing_committed(flow))
                    return 130
            if not confirmed:
                if not chained:
                    print(f"Nothing was created. {planned['position']}")
                    progress.say(nothing_committed(flow))
                return 1
            made = commit.create(flow.root, planned)
            print(ui.stage(f"Committed {made[:10]}", "COMPLETED") + f" on {planned['branch']}. Nothing was merged or pushed.")
        if not chained:
            print(planned["position"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"{ui.error_tag()} Not committed: {error}", file=sys.stderr)
        info = views.delivery_lookup(flow)
        if info and info["state"] == "patch":
            text, cmds = commit.patch_next_step(info)
            print(f"{text}\nNext: {cmds[0]}", file=sys.stderr)
        elif approved:
            print(f"The approval stands. When that is solved: {views.command(flow, 'commit')}", file=sys.stderr)
        return 1
    try:
        commit.record(flow, made)  # outside the try above: a state that cannot be saved is not "Not committed"
    except (VerrunError, OSError):
        progress.say("[VERRUN] The commit exists, but it could not be noted in the task state.")
    from . import task_summary
    task_summary.save(flow)
    retire_worktree(flow)
    return 0


CLOSABLE = {"BLOCKED", "PAUSED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}
CLOSED = {"CANCELLED", "COMPLETED"}  # a task in one of these stages cannot be resumed
# The commands that change a task. A task delivered by hand is final, so each answers that and changes nothing.
REFUSED_WHEN_DELIVERED = {"approve", "refine", "plan", "review-plan", "run", "resume", "pause", "cancel", "commit", "close"}


def refuse_delivered(state, task):
    """Exit code 1, after saying so, when the task was delivered by hand; otherwise None. Reads only."""
    from . import views
    hand = views.delivered(state.data)
    if hand is None:
        return None
    print(views.delivered_text(task["id"], hand), file=sys.stderr)
    return 1


def keep_title(flow):
    """Before require_refinement removes the refinement: keep its title. require_refinement saves the state."""
    if title := (flow.data.get("refinement") or {}).get("title"):
        flow.data["kept_title"] = title


def restart_refinement(flow):
    """Send a task back to be refined again, with its title and without a checkpoint of the old baseline."""
    keep_title(flow)
    flow.require_refinement()
    flow.data.pop("pending_refinement", None)  # saved with the new baseline; a stop before that is caught by refine


def drifted(flow):
    """Whether the source, the specification or the policy really differs from what the task was approved on. A stop of
    prepare() alone does not say so: a damaged saved plan stops it too, and that never restarts a refinement."""
    if "baseline" not in flow.data or not flow.spec_path.is_file():
        return False
    return (identity(flow.root, flow.cfg) != flow.data["baseline"] or flow.policy_hash() != flow.data["policy_hash"]
            or sha(flow.spec_path.read_bytes()) != flow.data["task_hash"])


def sent_back(flow):
    """A new baseline approval ended in BACKLOG: say what to run. Rules.approve already prints that when it sent the
    task back for a reason (its note says so), so it is not said twice."""
    from . import views
    note = (flow.data.get("events") or [{}])[-1].get("note") or ""
    if "no longer matches the project rules" not in note:
        print(f"A new refinement is required.\n\nNext:\n  {views.command(flow, 'refine', live=True)}")


HEX_COMMIT = re.compile(r"[0-9a-f]{4,40}")


def close_command(flow, args):
    """Close a task the owner finished by hand: it ends as cancelled does, keeps its evidence and says so.

    Allowed for a blocked or paused task and one waiting for the owner (an approval stage, or a refined task whose
    scope is not approved yet). A completed task and a task that runs are refused, the state unchanged.
    """
    key, stage, data = flow.task["id"], flow.data["stage"], flow.data
    waits = stage == "REFINED" and "baseline" not in data["approvals"]
    if stage == "COMPLETED" or not (waits or stage in CLOSABLE):
        reason = ("Task already completed" if stage == "COMPLETED" else
                  f"{key} is at {stage.lower().replace('_', ' ')}. close takes a task that is blocked, paused or "
                  "waiting for your approval.")
        print(f"[VERRUN] {reason}", file=sys.stderr)
        return 1
    sha = None
    if args.commit is not None:
        sha = args.commit.strip().lower()
        if not HEX_COMMIT.fullmatch(sha):  # before any Git call
            print("[VERRUN] --commit takes a hexadecimal commit SHA of 4 to 40 characters. Nothing was closed.",
                  file=sys.stderr)
            return 1
        if not commit.exists(flow.root, sha):
            print(f"[VERRUN] Commit {sha} is not in this repository. Nothing was closed.", file=sys.stderr)
            return 1
    flow.close_by_hand(sha)
    describe(flow)
    return 0


def retire_worktree(flow):
    """After a commit the IDE worktree has done its job. It goes, unless it holds something the owner made.

    The same check as ./verrun worktree ID --remove. Whatever happens here, the commit stands.
    """
    from . import views
    key, place = flow.task["id"], worktree.location(flow.root, flow.task["id"])
    if not place.exists():
        return
    try:
        kept = worktree.remove(flow.root, flow.state.directory, key, flow.cfg["quality"]["build_directories"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        progress.say(f"[VERRUN] IDE worktree · not removed: {error}")
        return
    if kept:
        progress.say("\n".join([f"[VERRUN] IDE worktree · kept, because Verrun did not write these: {place}",
                               *("  " + name for name in kept),
                               f"Move or restore them, then: {views.command(flow, 'worktree', '--remove')}"]))
    else:
        progress.say(f"[VERRUN] IDE worktree · removed: {place}")


def confirm_scope(question):
    if not at_terminal():
        return False
    try:
        return affirmative(terminal_answer(question)) and at_terminal()
    except Blocked:
        return False


def approval_boundary(flow, kind=None, *, verbose=False, screen=None, auto=None):
    """Explain the pending approval, ask for it, and confirm what was stored.

    auto: the command was typed with --auto. The same explanation is printed and the same binding is
    stored. Auto.refusal can stop any approval, even one the owner requested at the terminal.
    """
    from . import views

    def approve(name):
        if flow.data.get("refinement"):
            from .cli_commands.batch_order import require_scope
            require_scope(flow, flow.data["refinement"], getattr(auto, "batch_part", None))
        asked, wanted, planned, refused, offered = [], [], [], [], []
        risk = auto.asks(flow) if auto else None  # set: this approval is the owner's own, asked here
        # The scope approval of a task with changed test lines is the owner's own too, asked here at a terminal.
        lines = bool(auto and not risk and name == "baseline" and auto.asks_lines(flow))
        scope_warning = flow.scope_warning() if auto and auto.person and name == "baseline" else None
        required = bool(auto and approval_points.required(flow.cfg, name))
        if required and not auto.person:
            progress.say(f"[VERRUN] Project policy requires owner approval at {name}. "
                         f"Run {views.command(flow, 'resume')} in a terminal.")
            return False
        requested = required or bool(auto and auto.requested(name))
        own = bool(risk) or lines or bool(scope_warning) or requested

        def confirm(label, binding):
            asked.append(label)
            offer = commit_offer(flow) if label == "final" else None
            offered[:] = [bool(offer)]
            planned[:] = []
            calls = None
            try:
                calls = flow.planned_calls() if label in {"baseline", "new source baseline"} else None
                # Automatic summaries pass through progress.say, which sanitises before painting.
                summary = views.approval_summary(flow, label, binding, verbose=verbose, calls=calls,
                                                 colour=not auto and ui.enabled(),
                                                 ask_at=(*auto.ask_at, *approval_points.required_points(flow.cfg)) if auto else (),
                                                 auto_lines=lines and not scope_warning)
                planned[:] = [calls] if calls is not None and summary else []
            except (VerrunError, KeyError, OSError):
                # The explanation is a convenience. The exact identity can always be approved as it is.
                summary = False
            if summary is False and (binding.get("scope") or {}).get("test_updates"):
                progress.say("[VERRUN] The changes of existing test lines could not be shown, so they cannot be approved. "
                             "Nothing was approved.")
                return False
            if summary is None:
                progress.say("[VERRUN] The source changed while this approval was prepared. Nothing was approved; "
                             "run the command again.")
                return False
            if not auto and label in {"baseline", "new source baseline"} and (warning := flow.scope_warning()):
                progress.say(f"[VERRUN] {warning}.")
            if auto:
                refused[:] = [reason for reason in [auto.refusal(flow, label, calls, offer, asked=bool(risk),
                                                                 lines=lines and label == "baseline")] if reason]
            if requested and not refused and not summary:
                refused[:] = ["the requested approval could not be displayed"]
            if scope_warning and summary is not False:
                summary = f"{summary or ''}\n\n{scope_warning}."
            why = approval_rules.asks_owner(automatic=bool(auto), risk=risk, lines=lines, label=label,
                                            scope_warning=scope_warning, refused=bool(refused), shown=bool(summary),
                                            requested=requested)
            if why == "risk":
                progress.say(f"\n[VERRUN] Automatic run · the task's risk is {risk}, which a person approves. "
                             "You are asked here; nothing is approved without your answer.")
                answer = terminal_confirm(label, binding, summary or None, commit=offer)
            elif why == "lines":
                notice = ("\n\n[VERRUN] Automatic run · the specification changes existing test lines, which a person "
                          "approves. You are asked here; nothing is approved without your answer.")
                answer = terminal_confirm(label, binding, f"{summary or ''}{notice}", commit=offer)
            elif why in {"scope", "requested"}:
                answer = terminal_confirm(label, binding, summary, commit=offer)
            elif why is None:  # the automatic run answers: yes, unless a rule refused
                if scope_warning and not summary:
                    refused[:] = ["the scope requiring owner approval could not be displayed"]
                text = summary or f"Approve {label} for this exact identity?\n{json.dumps(binding, indent=2)}"
                progress.say_panel("\n" + text, panel="Approval")
                answer = False if refused else "commit"
            else:
                answer = terminal_confirm(label, binding, summary or None, commit=offer)
            wanted[:] = [bool(offer) and answer == "commit"]
            return answer

        done = flow.approve(name, confirm, **({"actor": auto.actor} if auto and not own else {}))
        if done and name == "baseline" and asked:
            # The model calls that were shown are the ones approved. Shown none: every call asks first.
            flow.grant(planned[0] if planned else [])
        if done:
            # A security task that nobody was asked about says so at each approval: it is never approved quietly.
            from .features import journal
            by = ""
            if auto and not own:
                branch = journal.active_branch(flow.root)
                by = f" Automatically for {branch}" if branch else f" Automatically, by {progress.shorten(auto.typed)}"
                if flow.security_review():
                    by += " · risk security, with the independent security review of the plan and of the candidate"
            progress.say("\n" + views.approved_text(flow, asked[-1] if asked else name) + by)
            if wanted == [True]:
                print(flush=True)
                commit_command(flow, approved=True)
            elif asked and asked[-1] == "final" and offered == [True]:
                flow.uncommitted = True  # approved without a commit: the command says so as its last line
        elif refused:
            progress.say_panel(f"\n[VERRUN] Automatic run stopped before this approval: {refused[0]}. Nothing was approved. "
                         f"A person decides from here: {views.command(flow, 'approve')}", panel="Summary")
        elif asked:
            progress.say("\nNot approved. " + (
                "The source, the specification or Verrun's rules changed before you were asked, so the earlier approvals "
                f"had ended and the task stays blocked. To be asked again: {views.command(flow, 'approve', '--baseline')}"
                if flow.data.get("stale") else "Nothing was changed."))
            if requested and not flow.data.get("stale"):
                resume = auto.feature_resume or views.command(flow, "resume", live=True)
                progress.say(f"To decide later, run {resume}")
            if at_terminal():
                progress.say("✗ Approval declined\n" + "─" * ui.width(78) + "\n")
        return done

    stage = flow.data["stage"]
    if kind == "baseline" or stage in {"BACKLOG", "REFINED"}:
        return approve("baseline")
    if stage == "PLAN_APPROVAL_REQUIRED":
        if not flow.has_approval("baseline") and not approve("baseline"):
            return False
        if not auto or auto.asks(flow) or auto.requested("plan") or (auto.person and approval_points.required(flow.cfg, "plan")):
            offer_plan(flow, screen)
        return approve("plan")
    if stage == "FINAL_APPROVAL_REQUIRED":
        if not auto or auto.asks(flow) or auto.requested("final") or (auto.person and approval_points.required(flow.cfg, "final")):
            offer_review(flow, screen)
        return approve("final")
    data = dict(flow.data)
    if stage in {"PAUSED", "BLOCKED"}:
        # An interrupted task is asked again by resume. Nothing is approved from an interrupted stage.
        data.update(stage=views.effective_stage(data), stale=False)
        waits = views.pending_approval(data)
        if waits in {"scope", "plan", "final"}:
            raise Blocked(f"{flow.task['id']} is {stage.lower()} at the {waits} approval. "
                          f"Run {views.command(flow, 'resume')} to be asked again.")
    try:
        what = views.headline(flow.data, planned=flow.planned())
    except (KeyError, StopIteration):
        what = stage
    raise Blocked(f"{flow.task['id']} waits for no approval: {what}. See {views.command(flow, 'status')}.")


def duplicate_text(cfg, local, key, text):
    """The notice for a text that matches a registered task: which part matched and where that task stands."""
    task = cfg["tasks"].get(key)
    stage = "unknown"
    if task:
        try:
            stage = State(safe_path(local, key), task).data["stage"]
        except (VerrunError, OSError, ValueError, KeyError):
            pass
    part = duplicate_part(task, text) if task else "same first line"
    note = " A new task needs a different first line." if stage in CLOSED else ""
    return f"[VERRUN] {key} · duplicate of existing task ({part}), status {stage}.{note}"


def same_request(task, text, kind, dependencies, requires_source=()):
    """Whether a typed request is the saved request of this task: same intake hash, kind and dependencies."""
    return (task.get("intake_hash") == sha(text.strip().encode()) and task.get("kind") == kind
            and task.get("dependencies", []) == list(dict.fromkeys([*dependencies, *requires_source]))
            and task.get("requires_source", []) == list(dict.fromkeys(requires_source)))


def first_line(text):
    """The first line of a typed request as register saves it as the title (the rule of intake.py:88)."""
    text = text.strip()
    return next((line.lstrip("# ").strip() for line in text.splitlines() if line.strip("# ")), "")[:140]


def other_request_lines(flow, task, text, kind, dependencies, auto):
    """What to say when a typed request has the first line of a saved task but is not that task's request."""
    from . import views
    key = task["id"]
    detail = []
    if task.get("intake_hash") == sha(text.strip().encode()):
        detail = ["  The kind differs." if task.get("kind") != kind else "  The dependencies differ."]
    flags = auto.flags() if auto else ["--auto"]
    return [f"[VERRUN] {key} has the same first line but another text. Nothing was started and no model was called.",
            *detail,
            f"  Saved: {task['title']}",
            f"  Typed: {first_line(text)}",
            f"  To start {key} as it is saved: {views.command(flow, 'refine')}, then {views.command(flow, 'run', *flags)}",
            "  Or type a new request with a different first line."]


def new_request(words):
    """The kind and the sentence of `new`: `new "sentence"` is a feature, `new bug "sentence"` names the kind."""
    usage = (f'Use: {cli()} new "what you want", or {cli()} new KIND "what you want" with KIND one of '
             + ", ".join(sorted(KINDS)))
    require(len(words) <= 2 and (len(words) == 1 or words[0] in KINDS), usage)
    require(words[-1].strip() and not (len(words) == 1 and words[0] in KINDS), usage)
    return (words[0] if len(words) == 2 else "feature"), words[-1]


def flow_for(root, cfg, task, state, args):
    subscription, claude = permissions(cfg, args)
    providers = Providers(cfg, subscription=subscription, claude=claude)
    providers.retry_agent = getattr(args, "retry_agent", False)
    automatic = getattr(args, "automatic_run", None)
    executor = automatic.executor if automatic else None
    quality = Quality(cfg, executor.cache if executor else check_cache(root, cfg), root=root, task_id=task.get("id"),
                      **({"execution": executor} if executor else {}),
                      permit=automatic.permit if automatic else None,
                      require_permit=bool(automatic or getattr(args, "auto", False)))
    flow = _new_workflow(root, cfg, task, state, providers, quality)
    flow.quality.attended = interactive_enabled(cfg, args) and at_terminal() and not quality.require_permit
    if interactive_enabled(cfg, args) and (automatic is None or automatic.person):
        def confirm_destructive_migration(binding, diff):
            if not at_terminal():
                return False
            progress.say("\n".join(progress.printable(line) for line in diff.splitlines()))
            return terminal_confirm("destructive database migration", binding)

        flow.confirm_destructive_migration = confirm_destructive_migration
    return flow


def check_cache(root, cfg):
    """Where the dependencies a check downloads stay between runs, in the ignored local area (cache_env)."""
    return root / cfg["verrun"]["local_directory"] / "cache/consumers"


def reverify_commit(root, cfg, directory, task, args):
    """Read historical state under its lock; write only a new attempt directory."""
    state = State(directory, task, args.pipeline)
    require(state.file.is_file(), "Reverification requires an existing historical attempt")
    state.command = "reverify"
    with state.lock():
        state = State(directory, task, args.pipeline)
        original = state.file.read_bytes()
        flow = flow_for(root, cfg, task, state, args)
        comparison, decision = reverify.comparison_decision(root, flow.data, args.from_commit)
        verified = None
        if decision.route == "reuse_if_valid":
            try:
                verified = reverify.verify_reuse(flow, comparison)
            except Blocked as error:
                decision = reverify.Decision("parked", str(error))
        require(state.file.read_bytes() == original, "Historical state changed during re-verification")
        if decision.route in {"fresh_green_review", "fresh_red_green_inventory"}:
            try:
                def new_flow(attempt):
                    fresh = flow_for(root, cfg, deepcopy(task), attempt, args)
                    fresh.more_calls = ask_for_more(fresh)
                    return fresh
                if decision.route == "fresh_green_review":
                    result = reverify.production_attempt(flow, comparison, original, new_flow)
                else:
                    def confirm(label, binding, diff):
                        from .task_views.approvals import lesson_lines
                        lines = [f"Approve {label}?", json.dumps(binding, indent=2),
                                 *lesson_lines(flow.data, binding), diff]
                        return terminal_confirm(label, binding, "\n".join(lines))
                    result = reverify.fresh_attempt(flow, comparison, original, new_flow, confirm)
            except (Blocked, UnicodeError) as error:
                decision = reverify.Decision("parked", str(error))
                result = reverify.write_attempt(directory, state_bytes=original, comparison=comparison, decision=decision)
        else:
            result = reverify.write_attempt(directory, state_bytes=original, comparison=comparison,
                                            decision=decision, verified=verified)
    if args.json:
        emit(result)
    else:
        print(f"{task['id']} · attempt {result['attempt']} · {result['status']} · {result['approval']}")
        print(result["reason"])
    return 0 if result["status"] == "VERIFIED" else 1


STOPPED = 2  # the exit code of an automatic run that stopped for a person; 0 is a commit, 1 a failed command


def unattended_execution_available(isolated=False):
    """Ordinary local runs never acquire unattended permissions."""
    return isolated and IsolatedExecution.available()


def offer_lessons(flow):
    """An optional owner decision after delivery cannot change a successful command's exit status."""
    def confirm(question):
        return affirmative(terminal_answer(question)) and at_terminal() and not ui.in_ci()

    try:
        if flow.data.get("learning_candidates") and not ui.in_ci() and at_terminal():
            lesson_review.publish(flow, confirm, inline=True)
    except (KeyboardInterrupt, EOFError, VerrunError, OSError, ValueError, KeyError, TypeError, AttributeError):
        progress.say(f"\n[VERRUN] Lesson review interrupted. The commit stands. "
                     f"Review later with {cli()} approve {flow.task['id']} --lessons")


def auto_result(flow, *, interactive=False):
    """Only report success for a verified branch commit or the approved patch the owner requested."""
    from . import views
    key = flow.task["id"]
    if getattr(flow, "uncommitted", False) and not flow.data.get("patch_delivery"):
        progress.say_panel(f"\n[VERRUN] Automatic run stopped for you at {key}. Approval saved.", panel="Summary")
        return STOPPED
    patch = flow.data.get("stage") == "COMPLETED" and flow.data.get("patch_delivery")
    try:
        info = views.delivery_lookup(flow) if patch else None
        if info and info["state"] == "patch":
            text, cmds = commit.patch_next_step(info)
            progress.say_panel(f"\n[VERRUN] Automatic run finished: {key} is verified and approved as a patch. "
                         f"{text} {criteria.CHECK_EACH}\nNext: {cmds[0]}", panel="Summary")
            return 0
        elif info and info["state"] == "unverified":
            made = None
        else:
            made = verified_delivery(flow)
    except (VerrunError, AttributeError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        made = None
    if made:
        if getattr(flow, "integrating", False):
            progress.say(f"[VERRUN] {key} · verified {made[:10]}. Checking the private branch before integration.")
            return 0
        progress.say_panel(f"\n[VERRUN] Automatic run finished: {key} is committed as {made[:10]} on {commit.branch(key)}. "
                     f"Nothing was merged or pushed: read it, then merge it yourself. {criteria.CHECK_EACH}", panel="Summary")
        if interactive:
            offer_lessons(flow)
        return 0
    target = "patch" if patch else f"commit on {commit.branch(key)}"
    detail = (f"Could not verify the approved {target} under the current policy. Inspect it with {views.command(flow, 'report')}."
              if flow.data["stage"] == "COMPLETED" else "See Next above.")
    progress.say_panel(f"\n[VERRUN] Automatic run stopped for you at {key}. {detail}", panel="Summary")
    return STOPPED


def automatic_intro(typed, first=None, *, cfg=None, part=None):
    from .workflow import SCOPE_REVIEW_FILES
    intro, stops, detail = automatic_run.automatic_intro_text(
        typed, first=first, scope_review_files=SCOPE_REVIEW_FILES, part=part,
    )
    if cfg and (choice := approval_points.gates(cfg)):
        stops = automatic_run.configured_stops(choice, approval_points.required_points(cfg),
                                               approval_points.limit(cfg, SCOPE_REVIEW_FILES))
    wrapped = ui.wrap(stops, indent="  ") if ui.terminal() else "  " + stops
    return ui.panel(intro + "\n" + wrapped + ("\n\n" + detail if detail else ""))


def enter_refinement(flow, args, session, typed, auto, flags, claude):
    """Enter refinement from new or an automatic resume. Only a ready specification can continue."""
    from . import views
    # Avoid a consent question for a call that cannot run. prepare() checks again under the task lock.
    if flow.task.get("requires_source"):
        try:
            flow.checked_source()
        except SourceRequired as error:
            print(f"{ui.error_tag()} {error}", file=sys.stderr)
            return STOPPED if auto else 1
    part = getattr(auto, "batch_part", None)
    heading = ("Check the saved specification first. A new refinement may need a model call."
               if part and part.get("specification") else "1 planned call before there is a specification to approve")
    first = model_block(heading, [flow.call("refine", "refiner")])
    if auto:
        if claude:
            setup_required(claude_reason(claude) + " Nobody is asked in an automatic run.", typed)
            return STOPPED
        if not check_commit_at_startup(flow, flow.root, flow.cfg, auto):
            return STOPPED
        print(automatic_intro(typed, first, cfg=flow.cfg, part=flow.task if part else None), flush=True)
    else:
        try:
            go = model_confirm(first + ("\n\n" + claude_note(claude) if claude else ""), "start")
        except Blocked:
            go = False
        if not go:
            step = views.next_step(flow)
            stepwise = ["Next: " + step["text"], *("  " + line for line in step["commands"])]
            print("\n".join(["No model was called.", *stepwise]))
            return 0
        if claude:
            flow.providers.claude = True
            flags.append("--authorize-claude")
    options = ["--" + name for name in ("no-check", "check", "retry-agent")
               if getattr(args, name.replace("-", "_"), False)]
    if getattr(args, "pipeline", None):
        options += ["--pipeline", args.pipeline]
    code = main(["refine", flow.task["id"], *flags, *options], flow.root, session=session,
                chained=True, typed=typed, carried=auto)
    if code == 130 and part:
        return code
    state = State(flow.state.directory, flow.task)
    if code or state.data["stage"] != "REFINED" or state.data["refinement"]["outcome"] != "ready":
        if auto and state.data["stage"] == "REFINED":
            progress.say_panel(f"\n[VERRUN] Automatic run stopped: the refinement says {state.data['refinement']['outcome']}, "
                         "not ready. Nothing was approved.", panel="Summary")
        return STOPPED if auto and state.data["stage"] != "FAILED" else code
    return None


def start(root, cfg, flow, screen, args, session, typed, auto=None):
    """At a terminal, `new` goes on from the registered sentence: one question before the first model call,
    the scope approval, which also covers the planned calls, and the final approval. Every no stops here
    with the task saved, and the step-by-step commands still work from wherever it stopped."""
    key = flow.task["id"]
    flags = ["--" + name for name in ("subscription-only", "authorize-claude") if getattr(args, name.replace("-", "_"))]
    # The pipeline is chosen by the refinement, so this is the default pipeline's answer. The run checks
    # the chosen one again before the scope is approved.
    likely = []
    for stage, role in (("refine", "refiner"), ("tests", "test_writer"), ("implement", "developer"),
                        ("final-review", "code_reviewer")):
        try:
            likely.append(flow.call(stage, role))
        except (Blocked, KeyError):
            pass
    claude = claude_unauthorized(flow, likely)
    code = enter_refinement(flow, args, session, typed, auto, flags, claude)
    if code is not None:
        return code
    print(f"\nSpecification · {flow.spec_path.relative_to(root).as_posix()}\n", flush=True)
    screen.markdown(flow.spec_path.read_text())
    print(flush=True)
    if auto:
        flags += auto.flags()
    return main(["run", key, *flags], root, session=session, typed=typed, carried=auto)


def before_first_call(flow, root, cfg, local, args):
    """Before the refiner is called: say what a dirty tree means, and stop when the project's own checks fail."""
    say = lambda text: print(text, flush=True)
    if note := precheck.uncommitted_note(root, cfg):
        say(note)
    if (getattr(flow, "auto", None) and isinstance(flow.quality, Quality) and flow.quality.execution.isolated
            and cfg["quality"].get("java_versions")):
        return True  # isolated_start ran after the build permit and never trusts host readiness
    if getattr(args, "no_check", False):
        flow.data["no_check"] = True
        flow.state.save()
        say("[CHECK] Skipped: --no-check")
        return True
    if flow.data.get("no_check"):
        return True
    check_typed = bool(getattr(args, "check", False))
    if not check_typed and not (precheck.wanted(cfg, flow.task) and both_streams_terminal()):
        return True
    options = {"quality": flow.quality} if flow.auto and isinstance(flow.quality, Quality) else {}
    announcement = (f"[CHECK] Checking the project before starting {flow.task['id']}."
                    if getattr(flow, "pinned_part", None) else CHECK_BY_DEFAULT)
    from .features import journal
    journal.activity(flow, "PRECHECK")
    return precheck.gate(root, cfg, local, check_cache(root, cfg), flow.task, flow.task["id"], say,
                         announce=None if check_typed else announcement, **options)


def refine_first(root, cfg, task, state, args, session, typed, auto):
    """The refinement an automatic resume starts with. None when the task is ready for its scope approval."""
    flow = flow_for(root, cfg, task, state, args)
    if not flow.providers.subscription:
        setup_required(SUBSCRIPTION_REASON, typed)
        return STOPPED
    refiner = flow.call("refine", "refiner")
    claude = claude_unauthorized(flow, [refiner])
    flags = ["--" + name for name in ("subscription-only", "authorize-claude")
             if getattr(args, name.replace("-", "_"), False)]
    return enter_refinement(flow, args, session, typed, auto, flags, claude)


_depth = 0  # how many commands are running inside each other: only the outermost one ends with the stop block
_subject = []  # (root, cfg, task, args) of the task the outermost command works on
_setup = []  # (reason, command) when the outermost command stopped for a consent that is missing


def print_stop_block():
    """The last block of a stopped task, from the state as it is saved now. Never hides or changes what the command did."""
    if not _subject:
        return
    from . import views
    root, cfg, task, args = _subject[0]
    try:
        local = safe_path(root, cfg["verrun"]["local_directory"])
        flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
        flow.collect_runs()
        if args.automatic_run:
            args.automatic_run.attach_advice(flow)
        block = views.stop_block(flow, views.status(flow, look(flow), settled=True), _setup[0] if _setup else None)
        if block:
            print("\n" + ui.panel(views.stop_block_text(block, ui.enabled()), "Action required", rules_only=True), flush=True)
    except (VerrunError, KeyError, OSError, subprocess.SubprocessError):
        pass


def describe_request(root, cfg, args, auto, typed):
    """The described request, or an exit code. What would refuse the task is checked before the owner answers."""
    require(interactive_enabled(cfg, args) and at_terminal() and not ui.in_ci(),
            f'--describe asks questions and needs an interactive terminal. Without one, use {cli()} new "..." or '
            f"write the whole description in a file and use {cli()} intake FILE.")
    start = use_case.from_request(args.kind, args.description)
    if reason := use_case.problem(start.request):
        raise Blocked(reason)
    if auto and not permissions(cfg, args)[0]:
        setup_required(SUBSCRIPTION_REASON, typed)
        return STOPPED
    known, _ = registration_match(safe_path(root, ".verrun/local"), cfg["tasks"], first_line(start.request),
                                  sha(start.request.encode()))
    require(not known, f"{known} already has this first line or this text. "
                       "Use a different first line for a new task.")

    def ask():
        text = use_case_editor.describe(start, input)
        if text is None:
            print(ui.footer("ok", "Description cancelled", "Nothing was registered or started."))
        return 0 if text is None else text

    return onboarding_step("Description", ask)


def onboarding_step(label, action):
    """An unanswered prompt stops the current command, including an init that continued to setup."""
    try:
        return action()
    except (KeyboardInterrupt, EOFError):
        print("\n" + ui.footer("error", f"{label} aborted", "No answer was given.", rule=True))
        return 130


@dataclass(frozen=True)
class _Invocation:
    """The original terminal command and the calls shared across its chained steps."""
    typed: str
    session: list
    direct: bool
    chained: bool
    carried: Auto | None


def register_request(root, cfg, local, screen, args, invocation):
    """Register new and imported requests before deciding whether to start refinement."""
    from . import views
    command, auto = args.command, args.automatic_run
    if command == "new" and auto and not auto.person and not unattended_execution_available():
        progress.say("[VERRUN] Unattended candidate checks require enforced OS isolation. "
                     "No task registered. Run new --auto in an interactive terminal.")
        return STOPPED
    if command == "new" and args.describe:
        described = describe_request(root, cfg, args, auto, invocation.typed)
        if isinstance(described, int):
            return described
        args.description = described
    text = args.description if command == "new" else args.file.read_text()
    priority = args.priority or {"security": "P0", "bug": "P1"}.get(args.kind, "P2")
    key, created = register(root, cfg, text, args.kind, priority, args.depends_on, imported=command == "intake",
                            requires_source=args.requires_source, title=getattr(args, "feature_name", None))
    cfg["tasks"].clear()
    load_tasks(root, cfg)
    task = cfg["tasks"][key]
    if created:
        replaces = task.get("replaces_cancelled")
        progress.say(f"[VERRUN] {key} · registered" + (f" · replaces cancelled {replaces}" if replaces else ""))
    else:
        progress.say(duplicate_text(cfg, local, key, text))
    flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
    differs = (command == "new" and not created and flow.data["stage"] == "BACKLOG"
               and not same_request(task, text, args.kind, args.depends_on, args.requires_source))
    if differs:
        progress.say("\n".join(other_request_lines(flow, task, text, args.kind, args.depends_on, auto)))
        if auto:
            return STOPPED
    if auto and not flow.providers.subscription:
        setup_required(SUBSCRIPTION_REASON, invocation.typed)
        return STOPPED
    if auto and not (command == "new" and flow.data["stage"] == "BACKLOG"):
        if flow.data["stage"] in CLOSED:
            progress.say(f"[VERRUN] Automatic run not started: {key} is {flow.data['stage'].lower()}. "
                         "A new task needs a different first line.")
            return STOPPED
        progress.say("[VERRUN] Automatic run not started: the task already exists and is past its registration. "
                     f"Continue it with {views.command(flow, 'resume', *auto.flags(flow.data['approvals']))}")
        return STOPPED
    if command == "new" and flow.data["stage"] == "BACKLOG" and not differs and flow.providers.subscription and (
            auto or (interactive_enabled(cfg, args) and at_terminal())):
        _subject[:] = [(root, cfg, task, args)]
        return start(root, cfg, flow, screen, args, invocation.session, invocation.typed, auto)
    step = views.next_step(flow)
    print(ui.panel("\n".join([ui.heading("Next:") + " " + step["text"], *(ui.next_command(line) for line in step["commands"])]),
                   rules_only=True))
    return 0


def suggest_command(root, cfg, local, args, invocation, interactive):
    from . import suggest
    scope = suggest.arguments(root, cfg, args.type, args.path)  # refused before consent is looked at
    subscription, claude = permissions(cfg, args)
    reason = (SUBSCRIPTION_REASON if not subscription and profile(cfg, suggest.ROLE)["provider"] != "local" else
              claude_reason([suggest.ROLE]) if not claude and profile(cfg, suggest.ROLE)["provider"] == "claude"
              else None)
    if not args.json:
        print(ui.header("suggest", root), flush=True)
    if reason:
        if args.json:
            emit({"type": args.type, "path": scope[0], "failure": reason, "calls": 0,
                  "suggestions": [], "dropped": [], "next": f"{cli()} setup"})
        else:
            with contextlib.redirect_stdout(ui.progress_stream()):
                setup_required(reason, invocation.typed)
            print(ui.footer("warn", "Suggest incomplete", "Setup required", rule=True))
        return STOPPED
    # With --json standard output is the one document: what a call says while it runs goes to standard error.
    with contextlib.redirect_stdout(ui.progress_stream(args.json)):
        found = suggest.search(root, cfg, local, Providers(cfg, subscription=subscription, claude=claude),
                               args.type, scope)
    choices = suggest.menu(found, args.limit or suggest.SHOWN)
    if args.json:
        emit(found if args.limit is None else {**found, "suggestions": choices.shown})
        return 1 if found["failure"] else 0
    choose = interactive and not ui.in_ci() and interactive_enabled(cfg, args)
    print(ui.panel(suggest.text(found, choosing=choose, choices=choices), "Suggestions", rules_only=True))
    if found["failure"] or not choose or not choices.shown:
        return 1 if found["failure"] else 0
    selected = onboarding_step("Suggest", lambda: suggest.choose(choices.shown, input))
    if isinstance(selected, int):
        return selected
    item, automatic = selected
    # The checked request is one positional argument. Even a leading option stays task text.
    flags = [flag for flag, value in (("--subscription-only", args.subscription_only),
                                      ("--authorize-claude", args.authorize_claude), ("--auto", automatic)) if value]
    return main(["new", *flags, "--", item["kind"], item["request"]], root,
                session=invocation.session, chained=True)


def batch_runner():
    """Resolve the live CLI functions when the queue starts, including any injected implementations."""
    from .cli_commands.batch_run import BatchRunner
    return BatchRunner(command=main, automatic=Auto, executor=IsolatedExecution,
                       available=unattended_execution_available, state=State, emit=emit, stopped=STOPPED)


def run_all(root, cfg, local, args, typed):
    return batch_runner().run_all(root, cfg, local, args, typed)


def main(argv=None, root=None, *, session=None, chained=False, typed=None, carried=None):
    """Run one command with colour and air on for its duration (they apply on an interactive terminal only).
    The setting of the caller is restored when the command ends, so a chained command nests correctly."""
    global _depth
    outermost = _depth == 0
    if outermost:
        _subject.clear()
        _setup.clear()
    previous = progress.style(True)
    _depth += 1
    try:
        code = _main(argv, root, session=session, chained=chained, typed=typed, carried=carried)
    finally:
        _depth -= 1
        progress.style(previous)
    if outermost:  # only after a normal return: an error that reaches run() is printed after this, and stays last
        print_stop_block()
    return code


def _main(argv=None, root=None, *, session=None, chained=False, typed=None, carried=None):
    """root: the repository to work on. None: the Git repository the owner stands in, so Verrun started by its
    full path works on that one; Verrun's own checkout outside any repository, as before.
    session: the model calls of the command the owner typed, shared by the commands it runs in turn.
    chained: this command is one of those, so the next one says what there is to say.
    typed: the command the owner typed, when this one was started by it.
    carried: the Auto shared by all steps of a single command, including its refinement."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        build_parser().print_help()
        return 0
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in {"run", "resume"} and args.auto and args.interactive is True:
        parser.error("argument --auto: not allowed with argument --interactive")
    importing = args.command == "resume" and args.from_commit is not None
    if importing and (args.recheck or args.auto or args.dry_run or args.interactive is False):
        parser.error("resume --from-commit requires interactive verification without --auto, --recheck or --dry-run")
    if args.command == "report" and bool(args.task) == args.stats:
        parser.error("report takes a task ID, or --stats for the totals of all tasks, but not both")
    if args.command == "report" and args.last is not None and (not args.stats or args.last < 1):
        parser.error("--last N requires report --stats and a positive integer")
    if args.command == "run-all" and args.json and not args.dry_run:
        parser.error("run-all --json requires --dry-run")
    if getattr(args, "json", False):
        progress.style(False)
    direct = typed is None
    if args.command == "refine" and args.answer is not None:
        # Setup can repeat this command. Never echo the answer, including the --answer=TEXT form.
        typed = shlex.join([cli(), "refine", args.task, "--answer", "your answer"])
    else:
        typed = typed or shlex.join([cli(), *argv])
    if args.command == "resume" and args.test_feedback is not None:
        require(args.retry_agent and not (importing or args.recheck or args.provider),
                "Use --test-feedback with resume ID --retry-agent and the current providers.")
        typed = shlex.join([cli(), "resume", args.task, "--retry-agent", "--test-feedback", "your observation",
                            *(["--max-calls", str(args.max_calls)] if args.max_calls is not None else []),
                            *(["--auto"] if args.auto else [])])
    feature_request = args.command == "feature"
    if args.command in {"new", "feature"}:
        from .cli_commands.request_input import resolve
        # A chained suggestion is model text, never permission to read a local file.
        resolve(args, new_request, detect_file=not chained and "--" not in argv)
    session = [] if session is None else session
    # init and setup prepare the checkout the owner stands in, a linked worktree included. Task commands keep
    # working on Verrun's own checkout for its own repository and its worktrees, as before.
    standing = (initialize.git_root(Path.cwd()) if args.command in {"init", "setup"}
                else initialize.target_root(Path.cwd(), ROOT)) if root is None else root
    # Outside any Git repository only Verrun's own folder is a place to work in (a candidate copy of the engine
    # has no .git): anywhere else a command would quietly work on Verrun's checkout instead of the owner's.
    require(standing is not None or Path.cwd().resolve().is_relative_to(ROOT.resolve()),
            f"{args.command} works on a Git repository. Run it from inside one, or run git init first.")
    root = standing or ROOT
    if args.command == "serve":
        progress.style(False)
        def make_flow(*parts):
            return flow_for(*parts, args)

        if args.read_only:
            interface = controller.ReadOnlyController(root, make_flow, look)
        else:
            interface = controller.Controller(root, make_flow, look, terminal_confirm)
        return controller.serve(interface, sys.stdin, sys.stdout)
    interactive = at_terminal()
    if feature_request and direct and not chained and interactive:
        from .cli_commands import feature_entry
        code = onboarding_step("First request", lambda: feature_entry.first_request(
            root, args, command=main, ask=input))
        if code is not None:
            return code
    initializing = args.command == "init"
    if args.command in {"init", "setup"} and sys.stdout.isatty() and not getattr(args, "json", False):  # once per typed command: init going on to setup is this same call
        print(progress.banner(sys.stdout) if ui.enabled() else progress.WORDMARK + "\n\n", end="")
    if args.command == "init":
        require(standing is not None, "init works on a Git repository. Run it from inside one, or run git init first.")
        if not (root / initialize.SHARED).is_file():
            initialize.check_earlier_settings(root)
        if args.review_checks:
            if args.json:
                return review_checks.run(root, ROOT, as_json=True)
            return onboarding_step("Init", lambda: review_checks.run(root, ROOT, ask=input if interactive else None))
        require(not args.json, "--json belongs to --review-checks")
        def start_project():
            code = initialize.init(root, ROOT, ask=input if interactive else None,
                                   accept=args.accept_proposal, chain=interactive, verbose=args.verbose)
            if code != 0 or not interactive:
                return code
            if not initialize.continue_to_setup(root, ROOT, input):
                return 1 if initialize.setup_needed(root, ROOT) else 0
            return None

        code = onboarding_step("Init", start_project)
        if code is not None:
            return code
        args.command = "setup"
    if not (root / initialize.SHARED).is_file():
        initialize.check_earlier_settings(root)
        raise Blocked(f"Verrun is not set up in {root}. Start with: {initialize.command(root, ROOT)} init")
    if initialize.context_only(root):
        if args.command == "setup":
            require(getattr(args, "provider", None) is None,
                    f"{initialize.NO_CHECKS} Configure the checks before choosing one provider for all task roles.")
            return onboarding_step("Setup", lambda: initialize.context_setup(root, ROOT, ask=input if interactive else None))
        cmd = initialize.command(root, ROOT)
        if args.command == "doctor":  # reads the machine: what is installed counts before the project has checks
            found = survey(root, initialize.context_report(root, ROOT), auth=args.auth)
            emit(found) if args.json else print("\n".join([doctor_text(root, found, next_step=False, verbose=args.verbose),
                                                            "", ui.heading("Next"), "  " + initialize.NO_CHECKS,
                                                            ui.command(f"{cmd} doctor")]))
            return 1
        if args.command == "models":
            code = show_models(root, initialize.context_report(root, ROOT), args)
            print("\nThese are the engine's defaults. " + initialize.NO_CHECKS)
            return code
        raise Blocked(f"Verrun cannot run {args.command} in this repository yet: .verrun/verrun.toml does not "
                      f"say how to build and test it. What works here now: {cmd} init, {cmd} setup, {cmd} doctor and "
                      f"{cmd} models. " + initialize.NO_CHECKS)
    if args.command == "config" and args.words[:1] == ["workflow"]:
        from .cli_commands import workflow_selection
        return workflow_selection.run(root, args.words[1:])
    if args.command == "config" and args.words[:1] == ["profile"]:
        from .cli_commands import profile as profile_command
        return profile_command.run(root, args.words[1:])
    cfg = load_config(root / ".verrun/verrun.toml")
    load_tasks(root, cfg)
    if args.command == "resume" and direct and not chained and carried is None:
        from .cli_commands import managed_resume
        alias = managed_resume.resolve(root, cfg, args, parser)
        if alias is not None:
            args, feature_request = alias, True
    if feature_request:
        from .cli_commands import feature_entry
        ask = terminal_answer if interactive and interactive_enabled(cfg, args) and not ui.in_ci() else None
        if direct and not chained and ask is not None:
            args.attended_batch = batch_runner()
            feature_entry.terminal_defaults(args)
    if getattr(args, "ask_at", None) and (not args.auto or args.interactive is False or getattr(args, "dry_run", False)):
        parser.error("--ask-at requires --auto without --non-interactive or --dry-run")
    wants_auto = getattr(args, "auto", False)
    limit = getattr(args, "max_calls", None)
    require(limit is None or (wants_auto and limit > 0), "--max-calls N goes with --auto, and N is at least 1")
    auto = carried
    if wants_auto and auto is None:
        auto = Auto(typed, limit, person=interactive_enabled(cfg, args) and at_terminal())
        auto.select_checkpoints(cfg, getattr(args, "ask_at", None), getattr(args, "pipeline", None))
    args.automatic_run = auto
    command = args.command
    screen = Display(cfg.get("display"), plain=getattr(args, "json", False) or "NO_COLOR" in os.environ)
    local = safe_path(root, cfg["verrun"]["local_directory"])
    invocation = _Invocation(typed=typed, session=session, direct=direct, chained=chained, carried=carried)
    if command == "findings":
        from . import findings
        emit(findings.run(root, cfg, local, args))
        return 0
    if feature_request:
        result = feature_entry.start(root, cfg, local, args, typed, command=main, ask=ask, emit=emit)
        if result is not None:
            # A managed request already printed its own recovery path. A nested
            # task's setup/resume commands would target the wrong checkout.
            _subject.clear()
            return result
    if command in {"new", "intake"}:
        return register_request(root, cfg, local, screen, args, invocation)
    if command == "doctor":
        found = survey(root, cfg, auth=args.auth)
        verdict = ready(found)
        emit(found) if args.json else print(doctor_text(root, found, checks=readiness.doctor_line(root, cfg, local),
                                                       verbose=args.verbose))
        return 0 if verdict else 1
    if command == "check" and args.integrated is not None:
        from .cli_commands.batch_integrate import Integration
        from . import together
        require(not args.together and not args.acceptance, "The pinned order already names all parts and the check")
        result = Integration(root, local, cfg, args.integrated).check(
            check_cache(root, cfg), lambda task: _new_workflow(
                root, cfg, deepcopy(task), State(safe_path(local, task["id"]), task), None, None))
        emit(result) if args.json else print(together.text(result))
        return 0 if result["complete"] else 1
    if command == "check" and (args.together or args.acceptance):  # read-only: 0 complete, 1 not, 2 wrong use
        from . import together
        try:
            found = together.run(root, cfg, local, check_cache(root, cfg), args.together, args.acceptance,
                                 lambda task: flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args))
        except together.Usage as error:
            print(f"{ui.error_tag()} {progress.printable(str(error))}", file=sys.stderr)
            return 2
        emit(found) if args.json else print(together.text(found))
        return 0 if found["complete"] else 1
    if command == "check":  # the checks of [quality] on the working tree: no provider, no consent, no task
        if not args.json:
            print(check.header(root, cfg), flush=True)
        found = check.run(root, cfg, local, check_cache(root, cfg), quiet=args.json)
        emit(found) if args.json else print(ui.panel(check.text(found), "Check summary", rules_only=True))
        return 0 if found["passed"] else 1
    if command == "suggest":
        return suggest_command(root, cfg, local, args, invocation, interactive)
    if command == "setup":
        code = onboarding_step("Setup", lambda: setup(root, cfg, ask=input if interactive else None,
                                                     provider=getattr(args, "provider", None),
                                                     first_request=chained))
        if code or not initializing or not interactive or chained:  # the continuing request has its own checks
            return code
        def offer_check():
            if ui.ask_yes_no(input, f"Run {cli()} check now?"):
                return main(["check"], root, session=session, chained=True)
            print(ui.command(f"{cli()} check"))
            return 0

        return onboarding_step("Check", offer_check)
    if command == "config":
        if args.words in (["sandbox"], ["sandbox", "off"]):
            from .verification.isolated_java import configure_profile
            confirm = (lambda prompt: affirmative(terminal_answer(prompt))) if at_terminal() else None
            return configure_profile(root, cfg["quality"], check_cache(root, cfg), confirm=confirm,
                                   remove=len(args.words) == 2)
        return configure(root, cfg, args.words)
    if command == "models":
        return show_models(root, cfg, args)
    if command == "lessons":
        from .cli_commands import lesson_overview
        return lesson_overview.run(root, cfg, local)
    if command == "rename":
        from .features import names
        return names.rename(root, local, args.feature_id, args.title)
    if command == "list":
        return cli_inspect.list_tasks(root, cfg, local, args)
    if command == "report" and args.stats:
        return cli_inspect.report_stats(local, args)
    if command == "backlog":
        return cli_inspect.backlog(root, cfg, local, screen)
    if command == "run-all":
        return run_all(root, cfg, local, args, typed)

    return _task_command(root, cfg, local, screen, args, invocation, importing=importing)


def _task_command(root, cfg, local, screen, args, invocation, *, importing):
    """Resolve the task and take the appropriate lock. Re-read state under the lock before any change."""
    from . import views
    command, auto = args.command, args.automatic_run

    def find(name):
        return cfg["tasks"].get(name) or next((t for t in cfg["tasks"].values() if t["id"] == name), None)

    if command in {"report", "show", "status"} and args.task and not find(args.task):
        from .features import names, receipts
        args.task = names.resolve(local, args.task, cfg["tasks"].values())
        if receipts.KEY.fullmatch(args.task):
            return cli_inspect.feature_view(root, local, args)
    if command == "status":
        selected = find(args.task) if args.task else None
        if args.task and not selected:
            raise Blocked(f"Unknown task: {args.task}. See {cli()} list.")
        if args.task and not args.json:
            _subject[:] = [(root, cfg, selected, args)]
        return cli_inspect.status(root, cfg, local, args, selected, flow_for=flow_for, emit_json=emit)
    task = find(args.task)
    if not task and command == "show" and re.fullmatch(r"R(?:[1-9]|1[0-2])", args.task):
        backlog = root / ".verrun/BACKLOG.md"
        for section in re.split(r"(?=^## R\d+\b)", backlog.read_text() if backlog.is_file() else "", flags=re.M):
            if section.startswith("## " + args.task + " "):
                screen.markdown(section.strip())
                return 0
    if not task:
        raise Blocked(f"Unknown task: {args.task}. See {cli()} list.")
    if args.pipeline and args.pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {args.pipeline}")
    directory = safe_path(local, task["id"])
    if command == "report" and args.debug:
        return cli_inspect.debug_report(directory, task, args)
    if command == "report" and args.compare_commit is not None:
        return compare_commit(root, directory, task, args)
    if command == "reverify":
        return reverify_commit(root, cfg, directory, task, args)
    # A precheck can save a BACKLOG with the default pipeline. An automatic resume refines that
    # task first, so defer the pipeline match until the locked read after refinement.
    automatic_resume = command == "resume" and auto
    state = State(directory, task, None if command == "refine" or automatic_resume else args.pipeline)
    batch_task = auto and (auto.executor is not None or getattr(auto, "batch_part", None) is not None)
    checkpoint = getattr(auto, "feature_checkpoint", None)
    paused_backlog = (checkpoint is not None and state.data["stage"] == "PAUSED"
                      and state.data.get("resume_stage") == "BACKLOG")
    if checkpoint:
        nested_refine = paused_backlog and invocation.chained and command == "refine"
        require((automatic_resume or nested_refine) and getattr(auto, "batch_part", None)
                and checkpoint.matches(root, state), "The interrupted part changed before startup.")
    if getattr(args, "test_feedback", None) is not None:
        from .workflow_steps.candidate_test_request import checked_feedback
        checked_feedback(state.data, args.test_feedback)
    if command in {"run", "resume"}:
        _subject[:] = [(root, cfg, task, args)]
    dry = getattr(args, "dry_run", False)
    if command in {"worktree", "commit"}:
        state.command = command
        with state.lock():  # both write or remove the worktree, so never beside a run of the same task
            state = State(directory, task, args.pipeline)
            if command in REFUSED_WHEN_DELIVERED and (code := refuse_delivered(state, task)) is not None:
                return code
            flow = flow_for(root, cfg, task, state, args)
            if command == "commit":
                return commit_command(flow, args.message, chained=invocation.chained)
            return worktree_command(flow, screen, args)

    def task_flow(current):
        if command != "refine" or args.answer is None:
            return flow_for(root, cfg, task, current, args)
        from .workflow_steps.clarification import checked_answer
        answer = checked_answer(current.data, args.answer)
        flow = flow_for(root, cfg, task, current, args)
        # Verify the saved question before a refusal could change the task or restart refinement.
        try:
            flow.prepare(write=False)
        except Blocked as error:
            raise Blocked(f"{error}. Check the task and run {cli()} refine {task['id']} "
                          "to refresh the question before answering.", code=error.code) from None
        flow.refinement_answer = answer
        return flow

    if command in {"show", "diff"} or dry:
        flow = task_flow(state)
        return diff(flow, screen, args) if command == "diff" else show(flow, screen, args, dry=dry)
    # Only the exact owner-confirmed pause can enter a nested refine. A new pause or
    # cancellation during startup still fails the stage or checkpoint check under lock.
    expected = None
    if invocation.chained and command == "refine":
        expected = "PAUSED" if paused_backlog else "BACKLOG"
    if command == "run" and invocation.carried:
        expected = "REFINED"
    if automatic_resume and (state.data["stage"] == "BACKLOG" or paused_backlog):
        # A task that is registered but not refined, or returned there by a new baseline: an automatic resume
        # refines it first, as `new --auto` does, and goes on from the specification.
        code = refine_first(root, cfg, task, state, args, invocation.session, invocation.typed, auto)
        if code is not None:
            return code
        checkpoint = None  # The nested refine consumed it under the task lock before the source check.
        expected = "REFINED"
        state = State(directory, task, args.pipeline)
    elif (automatic_resume and state.data["stage"] == "REFINED"
          and state.data["refinement"]["outcome"] == "ready" and not state.data.get("patch_delivery")):
        require(args.pipeline in (None, state.data["pipeline"]), "Pipeline is pinned to the task")
        if not check_commit_at_startup(flow_for(root, cfg, task, state, args), root, cfg, auto):
            return STOPPED
        expected = "REFINED"
    if command == "close" and not args.delivered_by_hand and views.delivered(state.data) is None:
        print(f"[VERRUN] Pass --delivered-by-hand to record a task you finished yourself, or use {cli()} cancel.",
              file=sys.stderr)
        return 1
    state.command = "cancel" if command == "close" else command  # the lock record names the cancel it ends as
    with state.lock():
        state = State(directory, task, None if command == "refine" else args.pipeline)
        if expected and state.data["stage"] != expected:
            progress.say(f"[VERRUN] {task['id']} changed during startup. It is now {state.data['stage']}. "
                         "Review it before continuing.")
            return STOPPED
        if checkpoint:
            require(checkpoint.matches(root, state), "The interrupted part changed during startup.")
            auto.feature_checkpoint = None
        elif batch_task and state.data["stage"] in INTERRUPTED:
            progress.say(f"[VERRUN] {task['id']} was interrupted. Review it before resuming.")
            return STOPPED
        if command in REFUSED_WHEN_DELIVERED and (code := refuse_delivered(state, task)) is not None:
            return code  # before anything is prepared or written, and not a Blocked: that would stop the task
        # Even a BACKLOG part may have an unfinished call on disk. Check under
        # its lock, including the nested refine command and non-Java projects.
        if batch_task and batch_queue.has_unknown_outcome_on_disk(directory, state.data, active=False):
            key = task["id"]
            progress.say(f"[VERRUN] {key} has a model call with unknown outcome. "
                         f"Resume at an interactive terminal with {cli()} resume {key}")
            return STOPPED
        flow = task_flow(state)
        if auto and (reason := auto.checkpoint_problem(flow)):
            progress.say(f"[VERRUN] Automatic run stopped: {reason}.")
            return STOPPED
        return _locked_command(flow, screen, args, local, invocation, importing=importing)


def _locked_command(flow, screen, args, local, invocation, *, importing):
    """Handle reports and imports before enabling the failure handler that records a task stop."""
    state, command, auto = flow.state, args.command, args.automatic_run
    if getattr(args, "test_feedback", None) is not None:
        from .workflow_steps.candidate_test_request import checked_feedback
        flow.test_feedback = checked_feedback(state.data, args.test_feedback)
    flow.pinned_part = getattr(auto, "batch_part", None)
    flow.integrating = bool(flow.pinned_part)
    if not flow.integrating and (command in {"resume", "refine", "run"} or flow.data.get("pending_refinement")):
        from .cli_commands.batch_order import pinned_part
        flow.pinned_part = pinned_part(flow)
    earlier = early_stops(flow) if "delivery_stops" not in flow.data else []
    if earlier:
        flow.data["delivery_stops"] = earlier
    chose_patch = auto and auto.patch_delivery and command in {"refine", "resume"}
    if (command == "refine" and earlier) or chose_patch:
        if chose_patch:
            flow.data["patch_delivery"] = True
        state.save()
        (state.directory / EARLY_STOPS).unlink(missing_ok=True)
    if command == "report":
        return report(flow, screen, args)  # before the handlers below: they note an error as a stop of the task
    if command == "approve" and args.lessons:
        require(at_terminal(), "Approving repository lessons requires a human terminal")
        lesson_review.publish(flow, lambda question: affirmative(terminal_answer(question)) and at_terminal())
        return 0
    if auto and flow.data["stage"] == "COMPLETED":
        return auto_result(flow)
    report_stage = live_status.reporter(flow, quiet=getattr(args, "json", False))

    def show_stage(phase=None):
        from .features import journal
        journal.activity(flow, phase)
        report_stage()

    def on_stage():
        mirror(flow, screen)
        show_stage()

    flow.on_stage = on_stage
    flow.verbose, flow.session = getattr(args, "verbose", False), invocation.session

    def confirm_interruption(crashes):
        # Only consult interactive settings when a new call would follow an unknown outcome.
        if not can_confirm_interruption(
            at_terminal=at_terminal(),
            auto_person=auto.person if auto else None,
            interactive=interactive_enabled(flow.cfg, args),
        ):
            return False
        return confirm_crash(crashes)

    flow.confirm_crash = confirm_interruption
    if auto:
        if auto.person and not flow.integrating:
            flow.confirm_scope = confirm_scope
            flow.scope_budget = auto.budget
        auto.attach_advice(flow)
        flow.call_limit = auto.budget(flow)
        if auto.limit is not None:
            flow.note_limit()
        flow.auto = True  # an empty correction after failed build checks is tested once by the engine itself
    if command == "close":
        return close_command(flow, args)  # outside the try: a Blocked in it would move the task to BLOCKED
    if importing:
        # A refused import, including a stale baseline, must leave the previous attempt untouched.
        def confirm_import(sha, diff):
            print(f"Manual proposal {sha} on {flow.data['baseline']['commit']}", flush=True)
            print("\n".join(progress.printable(line) for line in diff.splitlines()), flush=True)
            return affirmative(terminal_answer(
                "\nArchive this attempt and check the proposed code? This can run project commands, "
                "corrections and independent review. Final approval comes later. [y/N] "))

        try:
            require(interactive_enabled(flow.cfg, args) and at_terminal(),
                    "resume --from-commit requires an interactive terminal")
            if not flow.providers.subscription:
                setup_required(SUBSCRIPTION_REASON, invocation.typed)
                return 1
            flow.choose_provider(args.provider, args.model)
            if not flow.adopt(args.from_commit, confirm_import):
                print("Manual proposal declined. The current attempt is unchanged.")
                return 1
        except KeyboardInterrupt:
            return 130
        except (VerrunError, OSError, subprocess.SubprocessError) as error:
            print(f"{ui.error_tag()} Cannot import this commit. {error}", file=sys.stderr)
            return 1
    from .workflow_steps.owner_evidence import CheckpointChanged
    saved = state.file.read_bytes() if state.file.exists() else None
    preserve_checkpoint = False
    try:
        return _execute_locked(flow, screen, args, local, show_stage, invocation)
    except CheckpointChanged as error:
        preserve_checkpoint = True
        print(f"{ui.error_tag()} {error}. No approval saved. Inspect {cli()} report {flow.task['id']}.",
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        task_stops.record_interrupt(flow)
        from .features import journal
        if not (flow.integrating and journal.active_branch(flow.root)):
            describe(flow, attention=flow.rules_changed)
        return 130
    except (Blocked, ProcessFailure) as error:
        # Whether this stops the task or only the command, and as which stage, is decided in task_stops.
        stopped = task_stops.record_failure(flow, command, error)
        if stopped or flow.rules_changed:
            # Why it stopped and the exact command that continues it. Never let this hide the error.
            try:
                flow.collect_runs()
                describe(flow, attention=flow.rules_changed)
                if signed_out(error):
                    sign_in_required(flow, signed_out(error))
                if isinstance(error, LimitReached):
                    limit_reached(flow, error)
            except (VerrunError, KeyError, OSError):
                pass
        if auto and (flow.rules_changed or flow.data["stage"] != "FAILED"):
            progress.say_panel(f"\n[VERRUN] Automatic run stopped for you: {error}", panel="Summary")
            return STOPPED
        return 1
    finally:
        # Changed rules alone end nothing: a command that saved nothing before that stop leaves the file as it was.
        if not preserve_checkpoint and state.file.exists() and not (flow.rules_changed and state.file.read_bytes() == saved):
            flow.collect_runs()
            state.save()


def _execute_locked(flow, screen, args, local, show_stage, invocation):
    """Handle the command with the fresh, locked state. The caller records failures and saves on exit."""
    from . import views
    root, cfg, task, state = flow.root, flow.cfg, flow.task, flow.state
    command, auto, verbose = args.command, args.automatic_run, flow.verbose
    if command in {"pause", "cancel"}:
        # Before the identity check: stopping a task approves nothing, so it never needs a new
        # baseline first. A change in the source is still found when the task is taken up again.
        task_stops.request_stop(flow, command)
        describe(flow)
        return 0
    if command == "approve" and args.baseline:
        if not flow.data.get("stale"):
            try:
                flow.prepare()
            except Blocked:
                if not (flow.data.get("stale") or flow.rules_changed):
                    raise
        rules = flow.rules_changed
        stale = bool(flow.data.get("stale") or rules)  # read before the approval clears it
        if stale:
            keep_title(flow)  # before the approval can send the task back, so both are saved in one write
        if not approval_boundary(flow, "baseline", verbose=verbose, screen=screen):
            if stale and flow.data["stage"] == "BACKLOG":
                sent_back(flow)
            return 1
        if stale and not auto:
            flow.note_intervention("person_correction", "A new baseline was approved for "
                                   + ("changed rules" if rules else "a changed source"))
        describe(flow)
        return 0
    if command == "refine" and "baseline" not in flow.data:
        # Sent back after a checkpoint was saved: it belongs to the baseline that is gone.
        flow.data.pop("pending_refinement", None)
    if (command == "refine" and flow.data["approvals"] and flow.data["stage"] != "COMPLETED"
            and not flow.data.get("stale") and drifted(flow)):
        # Drift that nothing has recorded yet, for instance one that only status has seen: the refinement
        # starts again, as it does for recorded drift below. Any other stop is left to prepare().
        restart_refinement(flow)
    if command == "refine" and args.answer is None and not flow.data["approvals"]:
        # Nothing approved yet. Restart on drift unless an answer belongs to the old question.
        try:
            flow.prepare()
        except Blocked:
            if not (flow.data.get("stale") or flow.rules_changed):
                raise
            restart_refinement(flow)
    flow.prepare()
    if getattr(args, "recheck", False) and (refusal := flow.recheck_refusal()):
        # A refused flag changes nothing: the task stays where it is, with its budget and approvals.
        print(f"[VERRUN] {refusal}", file=sys.stderr)
        return 1
    if flow.data.get("pending_scope"):
        if command == "approve" and not args.baseline:
            if (local / "batch/order.json").exists():
                from .cli_commands.batch_order import require_scope
                require_scope(flow, scope_requests.verify(flow, flow.data["pending_scope"]))
            if not scope_requests.approve(flow, confirm_scope):
                return 1
            print(f"Scope approved. Continue with {views.command(flow, 'resume', '--auto')}")
            return 0
        print(f"Additional scope requires {views.command(flow, 'approve')} before resuming.")
        return STOPPED if auto else 1
    if command == "approve":
        from .workflow_steps import owner_evidence
        if not args.baseline and owner_evidence.eligible(flow.data):
            if not owner_evidence.accept(flow, terminal=at_terminal(), ask=terminal_answer):
                print("Not approved. The candidate and review are unchanged.")
                return 1
            print(owner_evidence.NOTE)
            return commit_command(flow, approved=True)
        if not approval_boundary(flow, "baseline" if args.baseline else None, verbose=verbose,
                                 screen=screen):
            return 1
        describe(flow)
        not_committed(flow)
        return 0
    if not flow.providers.subscription:
        setup_required(SUBSCRIPTION_REASON, invocation.typed)
        return STOPPED if auto else 0
    if command in {"run", "resume"}:
        try:
            choice = flow.choose_provider(args.provider, args.model)
        except Blocked as error:
            # A refused switch changes nothing: the task stays at its checkpoint with its approvals.
            print(f"{ui.error_tag()} {error}", file=sys.stderr)
            return 1
        # Naming Claude in this command is the owner's explicit choice of that account for it. A
        # provider remembered from an earlier command is not: a consent taken back stays taken back.
        if args.provider == "claude":
            flow.providers.claude = True
    if not auto and flow.data["stage"] == "COMPLETED":
        describe(flow, verbose=verbose)
        return 0
    for dependency in task.get("dependencies", []):
        prior = cfg["tasks"].get(dependency)
        require(prior and State(safe_path(local, prior["id"]), prior).data["stage"] == "COMPLETED",
                f"Dependency {dependency} is not complete")
    # A blocked resume may still change stage below. For a known stop, avoid asking for
    # build access or starting an isolated check that cannot advance the task.
    if (auto and command in {"run", "resume"} and flow.data["stage"] not in INTERRUPTED
            and not getattr(args, "recheck", False) and (reason := task_stops.unready_for_auto(flow))):
        if invocation.direct:
            print(automatic_intro(invocation.typed, cfg=flow.cfg), flush=True)
        return _unready(flow, reason)
    if auto and isinstance(flow.quality, Quality):
        if not auto.allow_builds(flow):
            return STOPPED
        flow.build_terminal = at_terminal
        if flow.quality.execution.isolated and cfg["quality"].get("java_versions"):
            from .features import journal
            journal.activity(flow, "PRECHECK")
            if not precheck.isolated_start(flow, local, progress.say):
                return STOPPED
    if command in {"resume", "refine"} and flow.data["stage"] in INTERRUPTED:
        was = flow.data["stage"]
        extra = None
        if command == "resume" and not auto and not getattr(args, "recheck", False):
            attended = interactive_enabled(cfg, args) and at_terminal()
            extra = flow.resume_review(lambda review: attended and confirm_correction(review))
            if extra is False:
                progress.say("[VERRUN] No extra correction approved. The review checkpoint is saved.")
                return 1
        if extra is None:
            if command == "resume":
                plan_scope.reopen(flow)
            state.move(flow.data["resume_stage"], "Explicit resume")
        # Both explicit resume --auto and a confirmed feature checkpoint are owner-initiated.
        if not auto:
            flow.note_intervention("takeover", f"{command} of a task that was {was.lower()}")
    if getattr(args, "recheck", False):
        flow.recheck()
        if not auto:  # the engine's own auto_recheck never comes through here
            flow.note_intervention("person_correction", "--recheck asked for the build checks again")
    if command == "refine" and "refinement" not in flow.data and not before_first_call(
            flow, root, cfg, local, args):
        return STOPPED if auto else 1
    lesson_review.say_if_kept(flow)
    if command == "refine" or (command == "resume" and flow.data["stage"] == "REFINING"):
        show_stage("REFINING")
        pipeline = args.pipeline or (auto.refinement_pipeline if auto else None)
        flow.refine(getattr(args, "provider", None), pipeline)
        flow.collect_runs()
        if auto:
            flow.call_limit = auto.budget(flow)
            progress.say(f"[VERRUN] {flow.pipeline} · up to {flow.call_limit} model calls for this task")
        if not (command == "resume" and auto):  # an automatic run goes on, and stops where Auto says
            if not (invocation.chained and flow.data.get("refinement", {}).get("outcome") == "ready"):
                describe(flow, verbose=verbose)
            return 0
    return _advance_task(flow, screen, args, show_stage, invocation)


def _unready(flow, reason):
    describe(flow, verbose=flow.verbose)
    progress.say_panel(f"\n[VERRUN] Automatic run stopped: {reason}. Nothing was approved.", panel="Summary")
    return STOPPED


def _advance_task(flow, screen, args, show_stage, invocation):
    """Resolve approvals, run to the requested stop and show the result."""
    from . import views
    command, auto, verbose = args.command, args.automatic_run, flow.verbose
    cfg = flow.cfg
    if command in {"plan", "review-plan"} and not flow.planned():
        # A wrong command is not a reason to stop the task: say what to run instead.
        print(f"[VERRUN] Pipeline {flow.pipeline} has no plan stage. "
              f"Use: {views.command(flow, 'run', live=True)}", file=sys.stderr)
        return 1
    interactive = interactive_enabled(cfg, args)
    if auto:
        # The approvals are answered by the rules of Auto, so the run goes on as an interactive one does.
        interactive = True
        if invocation.direct:
            print(automatic_intro(invocation.typed, cfg=flow.cfg), flush=True)
        if reason := auto.checkpoint_problem(flow) or task_stops.unready_for_auto(flow):
            return _unready(flow, reason)
        flow.more_calls = auto.more(flow)
        flow.extra_allowed = lambda calls: auto.allows(flow, calls)
    elif interactive:
        flow.more_calls = ask_for_more(flow)
        if at_terminal():
            flow.confirm_revision = confirm_revision
            flow.confirm_scope = confirm_scope
    if flow.data["stage"] == "REFINED" and not flow.has_approval("baseline"):
        show_stage()
        if not interactive:
            describe(flow, verbose=verbose)
            return 0
        claude = claude_unauthorized(flow, flow.planned_calls())
        if claude and (auto or not authorize_claude(flow, claude)):
            # Said before the scope is approved, not after two model calls have been spent on the way.
            setup_required(claude_reason(claude) + " Nothing was approved.",
                           views.command(flow, command, live=True))
            return STOPPED if auto else 1
        if not approval_boundary(flow, verbose=verbose, screen=screen, auto=auto):
            return STOPPED if auto else 1
    else:
        # A task taken up again: the next model call is checked here, before it is counted.
        claude = claude_unauthorized(flow, views.models(flow, views.roles_for(flow, flow.data["stage"])))
        if claude and (auto or not interactive or not authorize_claude(flow, claude)):
            setup_required(claude_reason(claude), views.command(flow, command, live=True))
            return STOPPED if auto else 1
    if command in {"plan", "review-plan"} and flow.data["stage"] in {
            "TEST_IMPLEMENTATION", "RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION",
            "FINAL_REVIEW", "FINAL_APPROVAL_REQUIRED", "COMPLETED"}:
        describe(flow, verbose=verbose)
        return 0
    stop = {"plan": "PLAN_READY", "review-plan": "PLAN_APPROVAL_REQUIRED"}.get(command)
    if command in {"run", "resume"}:
        mirror(flow, screen, offer=interactive and not auto)
    if command != "plan" or flow.data["stage"] in {"BACKLOG", "REFINED", "PLANNING"}:
        flow.advance(stop=stop)
    while command in {"run", "resume"} and interactive and flow.data["stage"] in {
            "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}:
        if not approval_boundary(flow, verbose=verbose, screen=screen, auto=auto):
            break
        if flow.data["stage"] == "COMPLETED":
            break  # nothing is left to run, and the stage hook would write a worktree the commit just removed
        flow.advance()
    # The status view refreshes the run list in memory. Lesson publication checks the exact
    # task state saved with the commit, including its original run list.
    saved_runs = flow.data["runs"]
    flow.collect_runs()
    describe(flow, verbose=verbose)
    if flow.data["stage"] == "COMPLETED" and worktree.exists(flow.root, flow.state.directory, flow.task["id"]):
        print(f"\nThe IDE worktree is still there. Remove it with {views.command(flow, 'worktree', '--remove')}")
    if auto:
        flow.data["runs"] = saved_runs
        # At a terminal, yes without "commit" deliberately leaves an approved candidate.
        code = auto_result(flow, interactive=auto.person)
        not_committed(flow)
        return code
    not_committed(flow)
    return 0


def run():
    """The installed command and python3 -m verrun."""
    if os.environ.get("VERRUN_STARTED_AS"):  # set by the launcher script of a source checkout: how it was started
        use(started_as(os.environ["VERRUN_STARTED_AS"], ROOT))
    else:
        use(INSTALLED)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[VERRUN] Interrupted.", file=sys.stderr)
        sys.exit(130)
    except EOFError:  # Ctrl-D at a question: no answer was given, so nothing was agreed to
        print("\n[VERRUN] No answer was given, so the command stopped.", file=sys.stderr)
        sys.exit(130)
    except BrokenPipeError:  # the reader went away, as in ./verrun backlog | head
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
    except (VerrunError, OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError,
            subprocess.SubprocessError) as error:
        if isinstance(error, Blocked) and str(error).startswith(("Unknown setting [", "Unsupported verrun.toml schema")):
            from .cli_commands import engine_version
            from .log_safety import diagnostic_line
            print(f"{ui.error_tag()} {diagnostic_line(str(error))[:400]}", file=sys.stderr)
            print(f"Running verrun {engine_version.identity(verbose=True)}\n"
                  "Before editing verrun.toml, check which version created it. "
                  "Run type -a verrun to find other installations.", file=sys.stderr)
        else:
            print(f"{ui.error_tag()} {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run()
