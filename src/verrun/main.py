"""The verrun command."""

import contextlib
import sys

if sys.version_info < (3, 11):
    sys.exit(f"Verrun needs Python 3.11 or newer. This is Python {sys.version.split()[0]}, the first python3 "
             "on your PATH. Install a newer one (on macOS: brew install python@3.13) and put it first on PATH.")

import argparse
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import termios
import tomllib
from uuid import uuid4

from . import (__version__, check, commit, initialize, metrics, precheck, progress, readiness, review_checks,
               scope_mentions, suggest, ui, views, worktree, reverify)
from . import controller, diagnostics, lesson_review
from . import scope_requests
from .build_execution import BuildPermit, setup_digest
from .cli import INSTALLED, cli, started_as, use
from .core import (Blocked, VerrunError, INTERRUPTED, State, atomic_write, identity, load_config, profile, require,
                   safe_path, sha)
from .display import Display, VIEWERS
from .intake import KINDS, PRIORITIES, duplicate_part, load_tasks, register
from .onboarding import configure, doctor_text, ready, setup, show_models, survey
from .providers import ADAPTERS, NAMES, ProcessFailure, Providers, SignInRequired
from .quality import Quality
from .workflow import LimitReached, Unauthorized, Workflow


ROOT = Path(__file__).resolve().parents[2]  # a source checkout's top; of no interest once installed

HELP = """\
Verrun: from one sentence to a tested, reviewed change you approve. Automate the work, keep the control.

Two commands to remember:
  new "what you want"   start a task and answer its questions
  status                where every task is, and the exact command that comes next

With --auto, allow build checks once at the terminal before the first model call. Verrun can then
approve the work through a local commit on verrun/ID. It stops when it needs your decision.

Everyday:
  new [KIND] "..."      KIND is feature (the default), bug, improvement, refactor, docs or security
  status [ID]           one task, or all of them
  resume ID             continue a task that stopped
  diff ID               the change, in the terminal or with --open in your diff viewer
  commit ID             the approved change as one local commit on verrun/ID

First time on this machine:
  init                  read this repository, create your personal settings, check README.md and AGENTS.md
  setup                 check the tools and write your personal settings
  doctor                what is installed and what is missing
  config                show or change a personal setting
  models                which model runs which role

Step by step, instead of answering the questions of new:
  refine ID   show ID   approve ID   plan ID   review-plan ID   run ID

More:
  suggest [KIND]        up to three small tasks worth starting, found with one model call
  check                 the build checks on the working tree, without a model call or a task
  intake FILE           register a task from a text or Markdown file
  list   backlog        every task on one line; the historical findings
  report ID             the result, its checks, approvals and measurements (--compare-commit SHA)
  reverify ID           create a new immutable verification attempt (--from-commit SHA)
  worktree ID           the candidate as a folder for your IDE
  run-all               run the open tasks in order
  pause ID   cancel ID   close ID --delivered-by-hand

Every command takes --help. Model calls need your yes; the build checks, Git and reports never call a model.
"""


def emit(value):
    """The --json form of a view: one JSON document on standard output and nothing else."""
    print(json.dumps(value, indent=2, ensure_ascii=False))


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
            tty_output.write(question)
            tty_output.flush()
            return tty_input.readline()
    except (OSError, termios.error) as error:
        raise Blocked("Approval requires a human terminal; use approve from Terminal, Warp or IntelliJ") from error


def affirmative(answer):
    """y, yes or approve in any letter case. Enter, n and everything else mean no."""
    return answer.strip().lower() in {"y", "yes", "approve"}


def terminal_confirm(kind, binding, summary=None, commit=None):
    """Ask the owner to approve. An approval records a decision; it never applies a change to the working tree.

    With commit, the branch a local commit can be made on, one more answer approves and asks for that commit.
    It is returned as "commit", which approves like any yes.
    """
    text = summary or f"Approve {kind} for this exact identity?\n{json.dumps(binding, indent=2)}"
    offer = f"c approves and commits it locally on {commit}, " if commit else ""
    answer = terminal_answer(f"\n{text}\n\n? Approve? y or yes approves, {offer}Enter or n declines: ")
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
    return "\n".join([f"[MODEL] {heading}", *("  " + line for line in views.calls_text(calls))])


def model_confirm(text, kind, count=1):
    """Ask the owner whether the model calls just shown may start. kind: "start" for the first call of a
    new task, "extra" for calls beyond the approved number, "authorize" for the Claude account alone.
    Only the terminal answers, and Enter means no."""
    question = ("Use this Claude account for this command?" if kind == "authorize"
                else f"Run {'this model' if count == 1 else 'these models'}?")
    return affirmative(terminal_answer(f"\n{text}\n\n{question} [y/N] "))


AUTO_STOPS = ("Stops for a person at: a specification that is not ready, scope over 6 files, risk deep, a change of existing test lines "
              "(asked of the owner at a terminal), "
              "a changed source, a blocked build, a review that needs more evidence, and the model call limit.")
# An automatic run never approves a task of this risk: a person does. Risk security is approved automatically,
# and still gets its independent security review of the plan and of the candidate, which must end in APPROVED.
PERSON_RISKS = {"deep"}


AUTO_HELP = ("ask once at the terminal to run build checks before the first model call, then automate "
             "approvals through a local commit on verrun/ID. Unattended checks require OS isolation. "
             "A change of existing test lines is asked of the owner at a terminal and stops the run elsewhere.")
# Fast covers refinement, testing, implementation, review, a retry and both writers plus a re-review.
# Standard also covers a security plan, its revision, independent reviews and a mixed correction.
FAST_CALLS, STANDARD_CALLS = 8, 18
# One extra pair of writers and a review on Fast, two rounds with both reviewers on Standard.
LARGE_SCOPE = 4
FAST_EXTENDED, STANDARD_EXTENDED = FAST_CALLS + 3, STANDARD_CALLS + 8
DEFAULT_BUDGET = (f"Fast {FAST_CALLS}, Standard {STANDARD_CALLS} "
                  f"({LARGE_SCOPE}+ files or security review: Fast {FAST_EXTENDED}, Standard {STANDARD_EXTENDED})")
MAX_CALLS_HELP = f"with --auto: total model calls including retries and corrections (defaults: {DEFAULT_BUDGET})"


def calls_ahead(flow, planned=None):
    """Model calls of this task that were made, plus the approved ones that have not started yet."""
    made = flow.calls_made()
    allowance = flow.data.get("model_calls")
    if allowance is None:
        return made + len(flow.planned_calls() if planned is None else planned)
    return made + sum(max(0, count - allowance["started"].get(stage, 0))
                      for stage, count in allowance["planned"].items())


@dataclass
class Auto:
    """One command typed with --auto: the yes a person would give, and the cases where it stops instead.

    It lasts for that command and is never read from a settings file. Its approvals go through the same
    rules as a person's, bound to the same hashes, and are stored with the command as their actor.
    """
    typed: str                 # the command as the owner typed it
    limit: int | None = None   # --max-calls: the most model calls the task may have used when this command ends
    person: bool = False       # the owner sits at this command's terminal and interactive use is on
    permit: BuildPermit | None = None
    consent_setup: str | None = None

    def budget(self, flow):
        """A total over the task's history. The refiner can select either pipeline."""
        if self.limit is not None:
            return self.limit
        detail = flow.data.get("refinement")
        if not detail:
            return STANDARD_EXTENDED
        files = set(detail.get("test_files") or []) | set(detail.get("implementation_files") or [])
        if len(files) >= LARGE_SCOPE or flow.security_review():
            return STANDARD_EXTENDED if flow.planned() else FAST_EXTENDED
        return STANDARD_CALLS if flow.planned() else FAST_CALLS

    def allow_builds(self, flow):
        """Bind one terminal answer to this task and build setup across chained CLI steps."""
        if not self.person or not flow.cfg["verrun"].get("interactive", True) or not at_terminal():
            progress.say("[VERRUN] Unattended candidate checks require enforced OS isolation. "
                         f"Continue in an interactive terminal with {views.command(flow, 'resume', *self.flags())}")
            return False
        key = flow.task["id"]
        setup = readiness.setup_digest(flow.cfg)
        digest = setup_digest(flow.cfg)
        mode = flow.quality.execution.mode
        flow.quality.require_permit = True
        if self.permit is not None:
            try:
                self.permit.validate(root=flow.root, task_id=key, setup=digest, mode=mode, operation="probe")
                require(setup == self.consent_setup, "Settings changed")
            except Blocked:
                progress.say("[VERRUN] The task or build settings changed after consent. Start the command again.")
                return False
            flow.quality.permit = self.permit
            return True
        quality = flow.cfg["quality"]
        checks = ", ".join(item["name"] for item in [*quality.get("prepare", []), *quality.get("derived", []),
                                                     *quality["checks"]])
        budget = f"limit {self.limit}" if self.limit is not None else DEFAULT_BUDGET
        question = (f"\n{key} · Build checks in {progress.printable(str(flow.root))}\n"
                    f"  .verrun/verrun.toml · RED, {checks}\n"
                    f"  Total model calls · {budget} · {flow.calls_made()} already used\n"
                    "  Project commands can run generated code with your account's permissions.\n"
                    "  This covers the source, candidate, derived files and repeat checks.\n"
                    "Allow build checks and this model budget for this command only? [y/N] ")
        try:
            accepted = affirmative(terminal_answer(question))
        except Blocked:
            accepted = False
        if not accepted or not at_terminal():
            progress.say("[VERRUN] Build permission was not granted. To continue in a terminal, run "
                         f"{views.command(flow, 'resume', *self.flags())}")
            return False
        self.consent_setup = setup
        self.permit = BuildPermit(flow.root, key, digest, uuid4().hex, execution_mode=mode)
        flow.quality.permit = self.permit
        return True

    def flags(self):
        """The flags that continue this run automatically: --auto, and the --max-calls the owner typed, unchanged."""
        return ["--auto", *(["--max-calls", str(self.limit)] if self.limit is not None else [])]

    @property
    def actor(self):
        return f"automatic · {self.typed}"

    def within(self, flow, extra=0, planned=None):
        """Keep calls already made and reserved, including the proposed batch, inside the total."""
        return calls_ahead(flow, planned) + extra <= self.budget(flow)

    def asks(self, flow):
        """The risk of this task when its approvals are asked of the owner at this terminal, else None.

        Auto never approves such a task. With the owner there, the question is put where they sit instead of
        ending the command and naming `approve`: the answer is theirs, and is stored as theirs."""
        risk = (flow.data.get("refinement") or {}).get("risk")
        return risk if self.person and risk in PERSON_RISKS else None

    def asks_lines(self, flow):
        """Whether the scope approval of this task is asked of the owner at this terminal because the specification
        changes existing test lines. A task of risk deep has its own question (asks) and is not covered here.
        Only the scope approval is asked this way; the plan and the final approval stay automatic."""
        return bool(self.person and flow.test_updates() and not self.asks(flow))

    def refusal(self, flow, label, calls, offer, asked=False, lines=False):
        """Why this approval is left to a person, or None when the automatic run may give it.
        asked: the owner answers this one at the terminal, so the risk is no reason to stop. The others are.
        lines: the owner answers the scope approval of a task with changed test lines at the terminal. It lifts
        only the test-lines reason: a new source baseline, the scope and call-limit reasons still stop the run."""
        risk = (flow.data.get("refinement") or {}).get("risk")
        if label == "new source baseline":
            return "the source, the specification or the Verrun rules changed since the last approval"
        if label == "baseline" and not self.person and (warning := flow.scope_warning()):
            return warning
        if risk in PERSON_RISKS and not asked:
            return f"the task's risk is {risk}, which a person approves"
        if label == "baseline" and flow.test_updates() and not asked and not lines:
            return "the specification changes existing test lines, which a person approves"
        if label == "baseline" and not asked and (outside := scope_mentions.contradictions(flow)):
            many = len(outside) > 1
            return (f"{scope_mentions.listed(outside)} {'are' if many else 'is'} named by the specification but "
                    f"not in the scope, and no task may change {'them' if many else 'it'} under [classification]")
        if label == "baseline" and not asked:
            refined = flow.data.get("refinement") or {}
            rules = flow.cfg["file_rules"]
            preserve = flow.task.get("kind") == "refactor" and refined.get("verification") == "preserve"
            if not preserve and not refined.get("test_files") and any(
                    rules.category(path) == "production" for path in refined.get("implementation_files") or []):
                return "the task changes production code and names no test file, so no test would show the change"
        if calls is not None and not self.within(flow, planned=calls):
            return (f"the task would use {calls_ahead(flow, calls)} model calls, more than the {self.budget(flow)} "
                    "this command allows (--max-calls)")
        if label == "final" and not offer:
            return "no local commit can be made of the candidate, so a person decides what happens to it"
        return None

    def allows(self, flow, calls):
        """Whether `calls` model calls beyond the approved ones get this run's yes. Nothing is said or changed."""
        return self.within(flow, extra=calls)

    def more(self, flow):
        """Approve a complete batch only when it fits the agreed budget."""
        def answer(calls, reason, approved):
            allowed = self.allows(flow, len(calls))
            rule = f"{'allowed' if allowed else 'not allowed'} within the limit of {self.budget(flow)}"
            progress.say(f"[VERRUN] Automatic run · {len(calls)} model call{'s' * (len(calls) > 1)} beyond the "
                         f"{approved} approved · {rule} · why: {reason}")
            return allowed
        return answer


def confirm_revision(number, reviews):
    return affirmative(terminal_answer(
        f"Start plan revision {number} and {reviews} independent reviews ({reviews + 1} model calls)? [y/N] "))


def confirm_correction(review):
    return affirmative(terminal_answer(
        f"GREEN passed. The {review} reached the correction limit. "
        "Allow one extra correction with the usual model budget, GREEN and independent review? [y/N] "))


def ask_for_more(flow):
    """The owner's answer to model calls beyond the number approved with the scope."""
    def ask(calls, reason, approved):
        heading = (f"{len(calls)} call{'s' * (len(calls) > 1)} beyond the {approved} you approved for "
                   f"{flow.task['id']}\n  Why: {reason}")
        try:
            return model_confirm(model_block(heading, calls), "extra", len(calls))
        except Blocked:
            return False  # no terminal to ask at: nothing starts
    return ask


def setup_required(reason, then):
    """No model call starts without the project's consent: which one is missing, and the two commands that go on."""
    _setup[:] = [(reason, then)]  # the stop block of this command says the same
    progress.say("\n".join(["", "[VERRUN] Verrun setup required", "", reason, ""]))
    print("\n".join([ui.heading("Run:"), ui.next_command(f"{cli()} setup"), "",
                     ui.heading("Then:"), ui.next_command(then), "", "No model call was started."]))


SUBSCRIPTION_REASON = ("This project has no saved confirmation that your subscriptions may be used, with paid "
                       "overages and additional API spending disabled.")


def signed_out(error):
    """The provider whose sign-in is missing or expired, when that is what stopped the task."""
    if isinstance(error, SignInRequired) or isinstance(error, ProcessFailure) and error.kind == "authentication":
        return getattr(error, "provider", None)
    return None


def step_name(flow):
    stage = views.effective_stage(flow.data)
    return next((name for name, stages in views.STEPS if stage in stages), stage)


def limit_reached(flow, error):
    """The typed --max-calls is used up: nothing more starts, and only the owner can raise it."""
    progress.say("\n".join(["", "[VERRUN] Model call limit reached", "", f"  Task         {flow.task['id']}",
                            f"  Calls used   {error.made}", f"  Limit        {error.limit}",
                            f"  Next step    {step_name(flow)}",
                            "", "No additional model call was started.", "Your task and candidate are saved.", "",
                            f"To continue, run the command above with a higher --max-calls than {error.limit}."]))


def sign_in_required(flow, provider):
    """A sign-in ended or was never made: what is kept, and the two commands that go on. Nothing signs in here."""
    progress.say("\n".join(["", "[VERRUN] Authentication required", "", f"  Provider   {NAMES.get(provider, provider)}",
                            f"  Task       {flow.task['id']}", f"  Stage      {step_name(flow)}", "",
                            "The task, its approvals, the candidate and earlier build results are saved. Nothing "
                            "switches to paid usage or to another provider.", "", "Run:", f"  {cli()} setup", "",
                            "Continue:", f"  {views.command(flow, 'resume', live=True)}"]))


def claude_reason(roles):
    return (f"Claude is configured for {', '.join(roles)}, but this project has no saved authorization to use "
            "your Claude subscription.")


def permissions(cfg, args):
    """Subscription use and Claude use for one command: given by its flags, or saved for this project by setup.

    Nothing else gives them: not the shared configuration, not a signed-in CLI, not a provider remembered for a task.
    """
    saved = cfg["verrun"]
    return (getattr(args, "subscription_only", False) or saved.get("subscription_confirmed", False),
            getattr(args, "authorize_claude", False) or saved.get("claude_authorized", False))


def claude_unauthorized(flow, calls):
    """The roles among these calls that run on Claude when this command was not allowed to use it."""
    if getattr(flow.providers, "claude", True):
        return []
    return list(dict.fromkeys(call["role"] for call in calls if call["provider"] == "claude"))


def claude_note(roles, also="also "):
    return (f"Claude is the model for {', '.join(roles)}. Your yes {also}authorizes this Claude account for "
            f"this command. Nothing is saved: {cli()} setup saves it for this project.")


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
    for name, content in sorted(flow.data["edits"].items()):
        source = safe_path(flow.root, name)
        if source.is_file():
            atomic_write(safe_path(before, name), source.read_bytes(), mode=0o400)
        atomic_write(safe_path(after, name), content.encode(), mode=0o400)
    return before, after


def mirror(flow, screen, *, offer=False, always=False, announce=True):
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
                              flow.data["edits"], flow.cfg["quality"]["build_directories"])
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
        viewer = screen.options["diff_viewer"] if screen else None
        if offer and viewer in {"intellij", "vscode"}:
            try:
                if affirmative(terminal_answer(f"\nOpen it in {VIEWERS[viewer]} now? y or yes opens it, "
                                               "Enter or n skips: ")):
                    screen.open_project(viewer, shown["path"])
            except Blocked:
                pass  # No terminal to ask at. The folder is named above.
    return shown


def current(shown):
    """Whether the worktree was written from the candidate just now, so that its local changes can stand for it."""
    return bool(shown) and not (shown["outdated"] or shown["moved"])


def review(flow, screen, found, viewer=None, shown=None):
    """Show the candidate where the owner prefers to read it. Nothing is applied anywhere.

    shown is the task's IDE worktree as mirror() left it, from a caller that holds the task lock.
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
        print(f"Could not start {VIEWERS[viewer]}. Compare these two folders yourself, or read the diff here "
              f"with {views.command(flow, 'diff')}:")
    print(f"  before  {before.relative_to(flow.root).as_posix()}\n  after   {after.relative_to(flow.root).as_posix()}")
    print("They are read-only copies of the changed files. Editing them changes nothing: the candidate, its "
          "checks and your working tree stay as they are.", flush=True)


def offer_review(flow, screen):
    """Before the final approval: offer the verified candidate in the owner's preferred viewer."""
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
    try:
        if commit.available(flow) is None:
            return commit.branch(flow.task["id"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        progress.say(f"[VERRUN] No local commit is offered: {error}")
    return None


def not_committed(flow):
    """The last line of a command in which the final approval was given without a commit."""
    if getattr(flow, "uncommitted", False):
        progress.say(f"[VERRUN] {flow.task['id']} is approved but not committed. "
                     f"Commit it with: {views.command(flow, 'commit')}")


def nothing_committed(flow):
    return f"[VERRUN] Nothing was committed. Commit it with: {views.command(flow, 'commit')}"


def commit_command(flow, first=None, *, approved=False):
    """Put the approved candidate on a branch of its own as one commit. Nothing is merged, pushed or applied.

    approved: the owner asked for the commit in the answer that approved the candidate, so that was the
    confirmation. A commit that cannot be made then leaves the approval as it is.
    """
    key = flow.task["id"]
    try:
        planned = commit.plan(flow, first)
        made = planned["existing"]
        if made:
            print(f"{key} is already committed: {made[:10]} on {planned['branch']}. Nothing was created.")
        else:
            print("\n".join([f"{key} · the approved candidate as one local commit",
                             f"  Branch    {planned['branch']}, new, from the approved baseline {planned['base'][:10]}",
                             f"  Files     {', '.join(planned['files'])}",
                             f"  Message   {planned['message'].splitlines()[0]}"]), flush=True)
            confirmed = approved
            if not approved:
                try:
                    confirmed = affirmative(terminal_answer(
                        "\nYour working tree, your index and the branch you are on are not touched.\n"
                        "Create this branch and commit? y or yes creates it, Enter or n declines: "))
                except KeyboardInterrupt:
                    progress.say("\n" + nothing_committed(flow))
                    return 130
            if not confirmed:
                print(f"Nothing was created. {planned['position']}")
                progress.say(nothing_committed(flow))
                return 1
            made = commit.create(flow.root, planned)
            print(f"Committed {made[:10]} on {planned['branch']}. Nothing was merged or pushed.")
        print(planned["position"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"[VERRUN] Not committed: {error}", file=sys.stderr)
        if approved:
            print(f"The approval stands. When that is solved: {views.command(flow, 'commit')}", file=sys.stderr)
        return 1
    try:
        commit.record(flow, made)  # outside the try above: a state that cannot be saved is not "Not committed"
    except (VerrunError, OSError):
        progress.say("[VERRUN] The commit exists, but it could not be noted in the task state.")
    retire_worktree(flow)
    return 0


CLOSABLE = {"BLOCKED", "PAUSED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}
CLOSED = {"CANCELLED", "COMPLETED"}  # a task in one of these stages cannot be resumed
# The commands that change a task. A task delivered by hand is final, so each answers that and changes nothing.
REFUSED_WHEN_DELIVERED = {"approve", "refine", "plan", "review-plan", "run", "resume", "pause", "cancel", "commit", "close"}


def refuse_delivered(state, task):
    """Exit code 1, after saying so, when the task was delivered by hand; otherwise None. Reads only."""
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
    stored; the answer comes from Auto.refusal instead of the terminal.
    """
    def approve(name):
        asked, wanted, planned, refused, offered = [], [], [], [], []
        risk = auto.asks(flow) if auto else None  # set: this approval is the owner's own, asked here
        # The scope approval of a task with changed test lines is the owner's own too, asked here at a terminal.
        lines = bool(auto and not risk and name == "baseline" and auto.asks_lines(flow))
        large = flow.scope_warning() if auto and auto.person and name == "baseline" else None
        own = bool(risk) or lines or bool(large)

        def confirm(label, binding):
            asked.append(label)
            offer = commit_offer(flow) if label == "final" else None
            offered[:] = [bool(offer)]
            planned[:] = []
            calls = None
            try:
                calls = flow.planned_calls() if label in {"baseline", "new source baseline"} else None
                summary = views.approval_summary(flow, label, binding, verbose=verbose, calls=calls,
                                                 auto_lines=lines and not large)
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
            if large and summary is not False:
                summary = f"{summary or ''}\n\n{large}."
            if auto and risk and not refused:
                progress.say(f"\n[VERRUN] Automatic run · the task's risk is {risk}, which a person approves. "
                             "You are asked here; nothing is approved without your answer.")
                answer = terminal_confirm(label, binding, summary or None, commit=offer)
            elif auto and lines and label == "baseline" and not refused:
                notice = ("\n\n[VERRUN] Automatic run · the specification changes existing test lines, which a person "
                          "approves. You are asked here; nothing is approved without your answer.")
                answer = terminal_confirm(label, binding, f"{summary or ''}{notice}", commit=offer)
            elif large and not refused and summary:
                answer = terminal_confirm(label, binding, summary, commit=offer)
            elif auto:
                if large and not summary:
                    refused[:] = ["the large scope could not be displayed"]
                progress.say("\n" + (summary or f"Approve {label} for this exact identity?\n"
                                     f"{json.dumps(binding, indent=2)}"))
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
            by = (f" Automatically, by {progress.shorten(auto.typed)}" + (
                " · risk security, with the independent security review of the plan and of the candidate"
                if flow.security_review() else "")) if auto and not own else ""
            progress.say("\n" + views.approved_text(flow, asked[-1] if asked else name) + by)
            if wanted == [True]:
                print(flush=True)
                commit_command(flow, approved=True)
            elif asked and asked[-1] == "final" and offered == [True]:
                flow.uncommitted = True  # approved without a commit: the command says so as its last line
        elif refused:
            progress.say(f"\n[VERRUN] Automatic run stopped before this approval: {refused[0]}. Nothing was approved. "
                         f"A person decides from here: {views.command(flow, 'approve')}")
        elif asked:
            progress.say("\nNot approved. Nothing was changed.")
            if at_terminal():
                progress.say("✗ Approval declined\n" + "─" * ui.width(78) + "\n")
        return done

    stage = flow.data["stage"]
    if kind == "baseline" or stage in {"BACKLOG", "REFINED"}:
        return approve("baseline")
    if stage == "PLAN_APPROVAL_REQUIRED":
        if not flow.has_approval("baseline") and not approve("baseline"):
            return False
        if not auto or auto.asks(flow):
            offer_plan(flow, screen)
        return approve("plan")
    if stage == "FINAL_APPROVAL_REQUIRED":
        if not auto or auto.asks(flow):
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


def same_request(task, text, kind, dependencies):
    """Whether a typed request is the saved request of this task: same intake hash, kind and dependencies."""
    return (task.get("intake_hash") == sha(text.strip().encode()) and task.get("kind") == kind
            and list(task.get("dependencies", [])) == list(dict.fromkeys(dependencies)))


def first_line(text):
    """The first line of a typed request as register saves it as the title (the rule of intake.py:88)."""
    text = text.strip()
    return next((line.lstrip("# ").strip() for line in text.splitlines() if line.strip("# ")), "")[:140]


def other_request_lines(flow, task, text, kind, dependencies, auto):
    """What to say when a typed request has the first line of a saved task but is not that task's request."""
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


def look(flow):
    """Check a task against the current source without changing anything. Returns what needs attention."""
    try:
        flow.prepare(write=False)
    except (Blocked, FileNotFoundError) as error:
        return str(error)
    return None


def describe(flow, *, attention=None, verbose=False, full=False, gap=True):
    """Print where the task is, why it stopped if it did, and the exact command that comes next."""
    info = views.status(flow, attention)
    print("\n" * gap + views.status_text(info, views.technical(flow) if verbose else None, full=full,
                                         colour=progress.coloured(sys.stdout)), flush=True)
    return info


def build_parser():
    parser = argparse.ArgumentParser(prog=cli(), usage=f"{cli()} COMMAND [options]", description=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"verrun {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND", prog=cli(),
                                     help=argparse.SUPPRESS)
    technical = "also show hashes, paths and timings"
    machine = "print one JSON document instead of text"
    server = commands.add_parser("serve", help="serve task status, events, diffs and approval previews")
    server.add_argument("--stdio", action="store_true", required=True)
    sub = commands.add_parser("init", help="read the repository you are in and prepare it for Verrun")
    sub.add_argument("--accept-proposal", action="store_true",
                     help="write a single proposed build configuration without asking. Multiple matches require "
                          "a choice in a terminal. The proposal is printed first and no check runs")
    sub.add_argument("--review-checks", action="store_true",
                     help="show how the accepted checks in .verrun/verrun.toml differ from what init proposes today, "
                          "and change them only with a yes. Runs no command of the project and calls no model")
    sub.add_argument("--json", action="store_true", help="with --review-checks: print the differences as one JSON "
                                                         "document and never ask")
    setup_parser = commands.add_parser("setup", help="check this machine and create personal settings")
    setup_parser.add_argument("--provider", choices=sorted(ADAPTERS),
                              help="use one signed-in provider for every role, with separate review sessions")
    doctor = commands.add_parser("doctor", help="check tools, providers and configuration")
    doctor.add_argument("--json", action="store_true", help=machine)
    doctor.add_argument("--verbose", action="store_true", help="show full paths to installed tools")
    doctor.add_argument("--auth", action="store_true",
                        help="also ask each configured provider's CLI whether it is signed in (no model call)")
    commands.add_parser(
        "check", help="run the build checks on the working tree: no model call, no task").add_argument(
        "--json", action="store_true", help=machine)
    suggestions = commands.add_parser(
        "suggest", help="one model call that proposes small tasks backed by evidence in the code and its history")
    suggestions.add_argument("type", nargs="?", metavar="TYPE", help="only this kind: " + ", ".join(sorted(KINDS)))
    suggestions.add_argument("--path", metavar="FOLDER", help="only tasks inside this folder of the repository")
    suggestions.add_argument("--json", action="store_true", help=machine)
    suggestions.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
    suggestions.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
    commands.add_parser("list", help="all tasks, one line each").add_argument(
        "--json", action="store_true", help=machine)
    status = commands.add_parser("status", help="where each task is and what to run next")
    status.add_argument("task", nargs="?")
    status.add_argument("--verbose", action="store_true", help=technical)
    status.add_argument("--json", action="store_true", help=machine)
    commands.add_parser("backlog", help="the historical findings and the task list")
    commands.add_parser("config", help="show or change your personal settings").add_argument(
        "words", nargs=argparse.REMAINDER, metavar="SETTING VALUE",
        help="nothing to show them, or: diff-viewer terminal|intellij|vscode|manual|custom [command ...], "
             "or: worktree on|off")
    models = commands.add_parser("models")
    models.add_argument("--pipeline")
    models.add_argument("--catalog", action="store_true", help="official non-inference catalog/auth probes")
    for name in ("new", "intake"):
        sub = commands.add_parser(name, usage=f'{cli()} new [KIND] "DESCRIPTION" [options]' if name == "new" else None)
        if name == "new":
            sub.add_argument("words", nargs="+", metavar='[KIND] "DESCRIPTION"',
                             help=f"what you want, in quotes; KIND is feature unless you name one of: "
                                  f"{', '.join(sorted(KINDS))}")
        else:
            sub.add_argument("file", type=Path)
            sub.add_argument("--kind", choices=sorted(KINDS), default="feature")
        sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--depends-on", action="append", default=[])
        if name == "new":
            sub.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
            sub.add_argument("--auto", action="store_true", help=AUTO_HELP)
            sub.add_argument("--non-interactive", dest="interactive", action="store_false", default=None,
                             help="register only. With --auto, unattended builds require enforced OS isolation")
            sub.add_argument("--max-calls", type=int, metavar="N", help=MAX_CALLS_HELP)
            sub.add_argument("--no-check", action="store_true", help=NO_CHECK_HELP)
            sub.add_argument("--check", action="store_true", help=CHECK_HELP)
    for name in ("show", "diff", "worktree", "commit", "refine", "plan", "review-plan", "approve", "run", "resume",
                 "run-all", "report", "reverify", "pause", "cancel", "close"):
        sub = commands.add_parser(name)
        if name != "run-all":
            sub.add_argument("task", nargs="?" if name == "report" else None)
        else:
            sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--pipeline")
        if name in {"show", "report", "approve", "run", "resume", "refine"}:
            sub.add_argument("--verbose", action="store_true", help=technical)
        if name in {"show", "diff", "report", "reverify"}:
            sub.add_argument("--json", action="store_true", help=machine)
        if name == "reverify":
            sub.add_argument("--from-commit", required=True, metavar="SHA",
                             help="verify a local commit without changing the historical task")
        if name == "report":
            sub.add_argument("--last", type=int, metavar="N", help="with --stats, count the N most recently active tasks")
            report_mode = sub.add_mutually_exclusive_group()
            report_mode.add_argument("--stats", action="store_true",
                                     help="totals over every saved task, from the saved state only; takes no task ID")
            report_mode.add_argument("--debug", action="store_true",
                                     help="inspect saved checkpoint counts, stops and open IDs without writing a report")
            report_mode.add_argument("--compare-commit", metavar="SHA",
                                     help="compare a local commit with the task's saved candidate and GREEN evidence")
        if name == "show":
            sub.add_argument("--plan", action="store_true", help="show the current plan instead of the specification")
        if name == "diff":
            sub.add_argument("--side-by-side", action="store_true", help="two columns; needs delta")
            sub.add_argument("--stat", action="store_true", help="only the changed files and line counts")
            sub.add_argument("--open", action="store_true",
                             help=f"show the changes in your preferred diff viewer ({cli()} config)")
            sub.add_argument("--viewer", choices=sorted(VIEWERS), help="use this viewer for this one command")
        if name == "worktree":
            sub.add_argument("--open", action="store_true", help=f"open the worktree in your editor ({cli()} config)")
            sub.add_argument("--remove", action="store_true",
                             help="remove the worktree, unless it holds changes Verrun did not write")
        if name == "commit":
            sub.add_argument("--message", help="the first line of the commit message instead of the generated one")
        if name == "close":
            sub.add_argument("--delivered-by-hand", action="store_true",
                             help="record that you finished this task yourself; it ends as cancelled does")
            sub.add_argument("--commit", metavar="SHA", help="the commit you made by hand; it must be in this repository")
        if name in {"refine", "plan", "review-plan", "run", "resume", "run-all", "reverify"}:
            if name != "reverify":
                sub.add_argument("--dry-run", action="store_true")
            sub.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
            sub.add_argument("--retry-agent", action="store_true", help="request a fresh result instead of a cached artifact")
        if name in {"run", "resume"}:
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--interactive", dest="interactive", action="store_true", default=None)
            group.add_argument("--non-interactive", dest="interactive", action="store_false")
            sub.add_argument("--auto", action="store_true", help=AUTO_HELP)
            sub.add_argument("--max-calls", type=int, metavar="N", help=MAX_CALLS_HELP)
        if name == "refine":
            sub.add_argument("--provider", choices=sorted(ADAPTERS))
            sub.add_argument("--no-check", action="store_true", help=NO_CHECK_HELP)
            sub.add_argument("--check", action="store_true", help=CHECK_HELP)
        if name in {"run", "resume"}:
            sub.add_argument("--provider", choices=sorted(ADAPTERS),
                             help="run the remaining model stages of this task on this signed-in provider; "
                                  "remembered for the task, and for claude it also authorizes Claude")
            sub.add_argument("--model", help="model for --provider instead of its default_model")
        if name == "resume":
            sub.add_argument("--from-commit", metavar="SHA",
                             help="review a local commit on the approved baseline and verify it as a manual proposal")
            sub.add_argument("--recheck", action="store_true",
                             help="after failed build checks, build the same candidate again without a model call")
        if name == "approve":
            approval = sub.add_mutually_exclusive_group()
            approval.add_argument("--baseline", action="store_true")
            approval.add_argument("--lessons", action="store_true",
                                  help="review and confirm repository lessons from a completed task")
    return parser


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
    quality = Quality(cfg, check_cache(root, cfg), root=root, task_id=task.get("id"),
                      permit=automatic.permit if automatic else None,
                      require_permit=bool(automatic or getattr(args, "auto", False)))
    flow = Workflow(root, cfg, task, state, providers, quality)
    flow.quality.attended = interactive_enabled(cfg, args) and at_terminal() and not quality.require_permit
    return flow


CHECK_HELP = "run the project's checks before the first model call, and stop without a model call when they fail"
NO_CHECK_HELP = ("do not run the project's checks before the first model call; remembered for the task. "
                 "Use it to work on a failing build itself")


def check_cache(root, cfg):
    """Where the dependencies a check downloads stay between runs, in the ignored local area (cache_env)."""
    return root / cfg["verrun"]["local_directory"] / "cache/consumers"


def show(flow, screen, args, *, dry=False):
    """The status block and one document: the specification, or with --plan the current plan."""
    attention = look(flow)
    wants_plan = getattr(args, "plan", False)
    try:
        plan = flow.read_artifact(flow.data["plan"]) if "plan" in flow.data else None
    except Blocked:
        plan = None
    specification = flow.spec_path.read_text() if flow.spec_path.is_file() else None
    if getattr(args, "json", False):
        emit({**views.status(flow, attention), "technical": views.technical(flow),
              "specification": specification, "plan": plan, "test_updates": flow.test_updates()})
        return 0
    describe(flow, attention=attention, verbose=getattr(args, "verbose", False), full=True, gap=False)
    if dry:
        print("\nDry run: no model was called and nothing was approved, built or changed.")
        return 0
    document = plan if wants_plan else specification
    if document is None:
        print("\nNo plan yet." if wants_plan else "\nThe specification file is missing.")
        return 0
    print(flush=True)
    screen.markdown(document)
    if flow.test_updates() and not wants_plan:
        print("\nExisting test lines that change with this task:")
        try:
            print("\n".join(views.test_update_lines(flow.root, flow.test_updates(), flow.test_updates(before_red=True))))
        except (VerrunError, OSError) as error:
            print(f"not shown: {error}")
    if plan and not wants_plan:
        print(f"\nThere is a plan: {views.command(flow, 'show', '--plan')}")
    return 0


def report(flow, screen, args):
    """Report the saved state and keep the report as REPORT.md. The task itself is never changed."""
    attention = look(flow)
    flow.collect_runs()
    info = views.status(flow, attention)
    text = views.report_markdown(flow, info, verbose=args.verbose)
    saved = (flow.state.directory / flow.artifact("REPORT.md", text)["path"]).relative_to(flow.root).as_posix()
    if args.json:
        emit({**info, "chosen_for_you": views.chosen_for_you(flow), "technical": views.technical(flow),
              **({"adoption": flow.data["adoption"]} if flow.data.get("adoption") else {}),
              "benchmark": views.measurements(flow, info),
              "runs": flow.data["runs"], "gates": flow.data["gates"], "events": flow.data["events"], "report": saved})
    else:
        screen.markdown(text)
        print(f"\nSaved as {saved}")
    return 0


def compare_commit(root, directory, task, args):
    """Read one saved state without constructing, preparing or locking a workflow."""
    data = State(directory, task, args.pipeline).data
    result = commit.compare(root, data, args.compare_commit)
    if args.json:
        emit(result)
    else:
        shown = result["commit"] or "unresolved commit"
        print(f"{task['id']} · {shown}")
        print(f"Content compared with saved candidate · {result['content']}")
        if "reason" in result:
            print(result["reason"])
        for difference in result["differences"]:
            path, reason = difference["path"], difference["reason"]
            print(f"  {path!r} · {reason}" if path is not None else f"  {reason}")
        tests = f" ({result['tests']} passing tests recorded)" if result["green"] == "recorded" else ""
        print(f"Saved candidate GREEN · {result['green'].replace('_', ' ')}{tests}")
        print(f"Saved candidate final review · {result['final_review'] or 'not recorded'}")
        print(f"Saved candidate final approval · {result['final_approval'].replace('_', ' ')}")
    return 0 if result["content"] == "match" and result["tests"] > 0 else 1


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
                        return terminal_confirm(label, binding,
                                                f"Approve {label}?\n{json.dumps(binding, indent=2)}\n{diff}")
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


def diff(flow, screen, args):
    """Show the candidate's changes. Nothing is applied and the working tree is not touched."""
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
               *("  " + line for line in views.changes_text(files))]
    if args.stat:
        print("\n".join(summary))
        return 0
    if args.open or args.viewer:
        print("\n".join(summary) + "\n", flush=True)
        shown = None
        if not args.viewer and screen.options["worktree"] == "on":
            try:
                flow.state.command = "diff"
                with flow.state.lock():
                    shown = mirror(flow, screen)
            except Blocked:
                progress.say("[VERRUN] IDE worktree · left as it is: a run owns this task and keeps it up to date")
        review(flow, screen, found, args.viewer, shown)
        return 0
    if not screen.rich():
        # Redirected or piped: exactly the patch, so it can go straight into a file or git apply --check.
        screen.write(found["diff"])
        return 0
    print("\n".join(summary) + "\n", flush=True)
    screen.diff(found["diff"], side_by_side=args.side_by_side)
    if attention:
        print(f"\nNote: {views.stopped_reason(flow.data, attention)}.")
    print("\nNothing was applied. Your working tree is unchanged.")
    return 0


def worktree_command(flow, screen, args):
    """Show, update, open or remove the task's IDE worktree. The candidate and its approvals are not touched."""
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
    shown = mirror(flow, screen, always=True, announce=False)
    if not shown:
        print(f"Nothing was created. {views.command(flow, 'status')} shows whether the task needs a new "
              "baseline first.")
        return 1
    files = len(flow.data["edits"]) - len([name for name in shown["foreign"] if name in flow.data["edits"]])
    print(f"{key} · IDE worktree" + (", created now" if shown["created"] else "") + f"\n  {shown['path']}")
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


STOPPED = 2  # the exit code of an automatic run that stopped for a person; 0 is a commit, 1 a failed command


def unattended_execution_available():
    """The local executor has no enforced OS isolation for unattended candidates."""
    return False


def verified_delivery(flow):
    """Read the archived approval and prove the exact commit still heads this task's local branch."""
    data = flow.data
    if data["stage"] != "COMPLETED":
        return None
    flow.prepare(write=False)
    candidate = flow.candidate_hash()
    review = data["final_review"]
    flow.read_artifact(review["artifact"])
    if (not flow.has_approval("final") or review["binding"] != flow.binding(diff=True)
            or review["verdict"] != "APPROVED"):
        return None
    saved = data.get("engine_commit", {})
    tip = commit.text(flow.root, "show-ref", "--verify", "--hash", "refs/heads/" + commit.branch(flow.task["id"]),
                      local_only=True)
    if "sha" in saved:
        if saved["sha"] != tip:
            return None
    else:
        # Recording the SHA can fail after the branch has been created. A copied trailer elsewhere
        # must never select a different commit, even when it is the newest hit in the log.
        hint = commit.recorded(flow.root, candidate)
        if not hint or (hint[0] != tip and commit.trailer(candidate) not in
                        commit.text(flow.root, "log", "-1", "--format=%B", tip, local_only=True).splitlines()):
            return None
    result = commit.compare(flow.root, data, tip)
    if (result["content"] == "match" and result["candidate"] == candidate and result["green"] == "recorded"
            and result["final_review"] == "APPROVED" and result["final_approval"] == "recorded"):
        return tip
    return None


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
    """How an automatic run ended: 0 with the candidate committed on its branch, otherwise STOPPED."""
    key = flow.task["id"]
    try:
        made = verified_delivery(flow)
    except (VerrunError, AttributeError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        made = None
    if made:
        progress.say(f"\n[VERRUN] Automatic run finished: {key} is committed as {made[:10]} on {commit.branch(key)}. "
                     "Nothing was merged or pushed: read it, then merge it yourself.")
        if interactive:
            offer_lessons(flow)
        return 0
    detail = (f"Could not verify the approved commit on {commit.branch(key)}. Inspect it with {views.command(flow, 'report')}."
              if flow.data["stage"] == "COMPLETED" else "See Next above.")
    progress.say(f"\n[VERRUN] Automatic run stopped for you at {key}. {detail}")
    return STOPPED


def start(root, cfg, flow, screen, args, session, typed, auto=None):
    """At a terminal, `new` goes on from the registered sentence: one question before the first model call,
    the scope approval, which also covers the planned calls, and the final approval. Every no stops here
    with the task saved, and the step-by-step commands still work from wherever it stopped."""
    key = flow.task["id"]
    step = views.next_step(flow)
    stepwise = ["Next: " + step["text"], *("  " + line for line in step["commands"])]
    flags = ["--" + name for name in ("subscription-only", "authorize-claude") if getattr(args, name.replace("-", "_"))]
    checking = ["--" + name for name in ("no-check", "check") if getattr(args, name.replace("-", "_"), False)]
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
    first = model_block("1 planned call before there is a specification to approve", [flow.call("refine", "refiner")])
    if auto and claude:
        setup_required(claude_reason(claude) + " Nobody is asked in an automatic run.", typed)
        return STOPPED
    if auto:
        print(f"[VERRUN] Automatic run · {progress.shorten(typed)}\n  {AUTO_STOPS}\n\n{first}", flush=True)
    else:
        try:
            go = model_confirm(first + ("\n\n" + claude_note(claude) if claude else ""), "start")
        except Blocked:
            go = False
        if not go:
            print("\n".join(["No model was called.", *stepwise]))
            return 0
    if claude:
        flow.providers.claude = True
        flags.append("--authorize-claude")
    code = main(["refine", key, *flags, *checking], root, session=session, chained=True, typed=typed, carried=auto)
    state = State(flow.state.directory, flow.task)
    if code or state.data["stage"] != "REFINED" or state.data["refinement"]["outcome"] != "ready":
        if auto and state.data["stage"] == "REFINED":
            progress.say(f"\n[VERRUN] Automatic run stopped: the refinement says {state.data['refinement']['outcome']}, "
                         "not ready. Nothing was approved.")
        return STOPPED if auto and state.data["stage"] != "FAILED" else code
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
    return precheck.gate(root, cfg, local, check_cache(root, cfg), flow.task, flow.task["id"], say,
                         announce=None if check_typed else CHECK_BY_DEFAULT, **options)


def refine_first(root, cfg, task, state, args, session, typed, auto):
    """The refinement an automatic resume starts with. None when the task is ready for its scope approval."""
    flow = flow_for(root, cfg, task, state, args)
    if not flow.providers.subscription:
        setup_required(SUBSCRIPTION_REASON, typed)
        return STOPPED
    refiner = flow.call("refine", "refiner")
    claude = claude_unauthorized(flow, [refiner])
    if claude:
        setup_required(claude_reason(claude) + " Nobody is asked in an automatic run.", typed)
        return STOPPED
    first = model_block("1 planned call before there is a specification to approve", [refiner])
    print(f"[VERRUN] Automatic run · {progress.shorten(typed)}\n  {AUTO_STOPS}\n\n{first}", flush=True)
    flags = ["--" + name for name in ("subscription-only", "authorize-claude")
             if getattr(args, name.replace("-", "_"), False)]
    code = main(["refine", task["id"], *flags], root, session=session, chained=True, typed=typed, carried=auto)
    state = State(state.directory, task)
    if code or state.data["stage"] != "REFINED" or state.data["refinement"]["outcome"] != "ready":
        if state.data["stage"] == "REFINED":
            progress.say(f"\n[VERRUN] Automatic run stopped: the refinement says {state.data['refinement']['outcome']}, "
                         "not ready. Nothing was approved.")
        return STOPPED if state.data["stage"] != "FAILED" else code
    return None


_depth = 0  # how many commands are running inside each other: only the outermost one ends with the stop block
_subject = []  # (root, cfg, task, args) of the task the outermost command works on
_setup = []  # (reason, command) when the outermost command stopped for a consent that is missing


def print_stop_block():
    """The last block of a stopped task, from the state as it is saved now. Never hides or changes what the command did."""
    if not _subject:
        return
    root, cfg, task, args = _subject[0]
    try:
        local = safe_path(root, cfg["verrun"]["local_directory"])
        flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
        flow.collect_runs()
        if getattr(args, "auto", False):  # the commands it prints continue the run as the run's own Next row does
            limit = getattr(args, "max_calls", None)
            flow.auto_flags = lambda: ["--auto", *(["--max-calls", str(limit)] if limit is not None else [])]
        block = views.stop_block(flow, views.status(flow, look(flow), settled=True), _setup[0] if _setup else None)
        if block:
            print("\n" + views.stop_block_text(block, progress.coloured(sys.stdout)), flush=True)
    except (VerrunError, KeyError, OSError, subprocess.SubprocessError):
        pass


def onboarding_step(label, action):
    """An unanswered prompt stops the current command, including an init that continued to setup."""
    try:
        return action()
    except (KeyboardInterrupt, EOFError):
        print("\n" + ui.footer("error", f"{label} aborted", "No answer was given.", rule=True))
        return 130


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
    if getattr(args, "json", False):
        progress.style(False)
    direct = typed is None
    typed = typed or shlex.join([cli(), *argv])
    if args.command == "new":
        args.kind, args.description = new_request(args.words)
    wants_auto = getattr(args, "auto", False)
    limit = getattr(args, "max_calls", None)
    require(limit is None or (wants_auto and limit > 0), "--max-calls N goes with --auto, and N is at least 1")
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
        interface = controller.Controller(root, lambda *parts: flow_for(*parts, args), look, terminal_confirm)
        return controller.serve(interface, sys.stdin, sys.stdout)
    interactive = at_terminal()
    initializing = args.command == "init"
    if args.command in {"init", "setup"} and sys.stdout.isatty() and not getattr(args, "json", False):  # once per typed command: init going on to setup is this same call
        print(progress.banner(sys.stdout) if ui.enabled() else progress.WORDMARK + "\n\n", end="")
    if args.command == "init":
        require(standing is not None, "init works on a Git repository. Run it from inside one, or run git init first.")
        require((root / ".verrun").exists() or not (root / initialize.EARLIER).is_dir(), initialize.earlier_settings(root))
        if args.review_checks:
            if args.json:
                return review_checks.run(root, ROOT, as_json=True)
            return onboarding_step("Init", lambda: review_checks.run(root, ROOT, ask=input if interactive else None))
        require(not args.json, "--json belongs to --review-checks")
        def start_project():
            code = initialize.init(root, ROOT, ask=input if interactive else None,
                                   accept=args.accept_proposal, chain=interactive)
            if code != 0 or not interactive:
                return code
            if not initialize.continue_to_setup(root, ROOT, input):
                return 1 if initialize.setup_needed(root, ROOT) else 0
            return None

        code = onboarding_step("Init", start_project)
        if code is not None:
            return code
        args.command = "setup"
    if not (root / ".verrun/verrun.toml").is_file():
        require(not (root / initialize.EARLIER).is_dir(), initialize.earlier_settings(root))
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
    cfg = load_config(root / ".verrun/verrun.toml")
    load_tasks(root, cfg)
    auto = carried
    if wants_auto and auto is None:
        auto = Auto(typed, limit, person=interactive_enabled(cfg, args) and at_terminal())
    args.automatic_run = auto
    command = args.command
    screen = Display(cfg.get("display"), plain=getattr(args, "json", False) or "NO_COLOR" in os.environ)
    local = safe_path(root, cfg["verrun"]["local_directory"])
    if command == "new" and auto and not auto.person and not unattended_execution_available():
        progress.say("[VERRUN] Unattended candidate checks require enforced OS isolation. "
                     "No task registered. Run new --auto in an interactive terminal.")
        return STOPPED
    if command in {"new", "intake"}:
        text = args.description if command == "new" else args.file.read_text()
        priority = args.priority or {"security": "P0", "bug": "P1"}.get(args.kind, "P2")
        key, created = register(root, cfg, text, args.kind, priority, args.depends_on, imported=command == "intake")
        progress.say(f"[VERRUN] {key} · registered" if created else duplicate_text(cfg, local, key, text))
        cfg["tasks"].clear()
        load_tasks(root, cfg)
        task = cfg["tasks"][key]
        flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
        differs = (command == "new" and not created and flow.data["stage"] == "BACKLOG"
                   and not same_request(task, text, args.kind, args.depends_on))
        if differs:
            progress.say("\n".join(other_request_lines(flow, task, text, args.kind, args.depends_on, auto)))
            if auto:
                return STOPPED
        if auto and not flow.providers.subscription:
            setup_required(SUBSCRIPTION_REASON, typed)
            return STOPPED
        if auto and not (command == "new" and flow.data["stage"] == "BACKLOG"):
            if flow.data["stage"] in CLOSED:
                progress.say(f"[VERRUN] Automatic run not started: {key} is {flow.data['stage'].lower()}. "
                             "A new task needs a different first line.")
                return STOPPED
            progress.say("[VERRUN] Automatic run not started: the task already exists and is past its registration. "
                         f"Continue it with {views.command(flow, 'resume', *auto.flags())}")
            return STOPPED
        if command == "new" and flow.data["stage"] == "BACKLOG" and not differs and flow.providers.subscription and (
                auto or (interactive_enabled(cfg, args) and at_terminal())):
            _subject[:] = [(root, cfg, task, args)]
            return start(root, cfg, flow, screen, args, session, typed, auto)
        step = views.next_step(flow)
        print("\n".join(["Next: " + step["text"], *("  " + line for line in step["commands"])]))
        return 0
    if command == "doctor":
        found = survey(root, cfg, auth=args.auth)
        verdict = ready(found)
        emit(found) if args.json else print(doctor_text(root, found, checks=readiness.doctor_line(root, cfg, local),
                                                       verbose=args.verbose))
        return 0 if verdict else 1
    if command == "check":  # the checks of [quality] on the working tree: no provider, no consent, no task
        if not args.json:
            print(check.header(root, cfg), flush=True)
        found = check.run(root, cfg, local, check_cache(root, cfg), quiet=args.json)
        emit(found) if args.json else print(check.text(found))
        return 0 if found["passed"] else 1
    if command == "suggest":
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
                    setup_required(reason, typed)
                print(ui.footer("warn", "Suggest incomplete", "Setup required", rule=True))
            return STOPPED
        # With --json standard output is the one document: what a call says while it runs goes to standard error.
        with contextlib.redirect_stdout(ui.progress_stream(args.json)):
            found = suggest.search(root, cfg, local, Providers(cfg, subscription=subscription, claude=claude),
                                   args.type, scope)
        choose = not args.json and interactive and not ui.in_ci() and interactive_enabled(cfg, args)
        emit(found) if args.json else print(suggest.text(found, choosing=choose))
        if found["failure"] or not choose or not found["suggestions"]:
            return 1 if found["failure"] else 0
        selected = onboarding_step("Suggest", lambda: suggest.choose(found, input))
        if isinstance(selected, int):
            return selected
        item, automatic = selected
        # The checked request is one positional argument. Even a leading option stays task text.
        flags = [flag for flag, value in (("--subscription-only", args.subscription_only),
                                          ("--authorize-claude", args.authorize_claude), ("--auto", automatic)) if value]
        return main(["new", *flags, "--", item["kind"], item["request"]], root, session=session, chained=True)
    if command == "setup":
        code = onboarding_step("Setup", lambda: setup(root, cfg, ask=input if interactive else None,
                                                     provider=getattr(args, "provider", None)))
        if code or not initializing or not interactive:
            return code
        def offer_check():
            if ui.ask_yes_no(input, f"Run {cli()} check now?"):
                return main(["check"], root, session=session, chained=True)
            print(ui.command(f"{cli()} check"))
            return 0

        return onboarding_step("Check", offer_check)
    if command == "config":
        return configure(root, cfg, args.words)
    if command == "models":
        return show_models(root, cfg, args)
    if command == "list":
        entries = views.task_list(root, cfg, local)
        emit({"tasks": entries}) if args.json else print(views.list_text(entries))
        return 0
    if command == "report" and args.stats:
        result = metrics.stats(local, last=args.last)  # local history only, no network, model or Git
        emit(result) if args.json else print("\n".join(metrics.stats_lines(result)))
        return 0
    if command == "backlog":
        backlog = root / ".verrun/BACKLOG.md"  # optional: a project's own list of recommendations
        if backlog.is_file():
            screen.markdown(backlog.read_text())
        print("\n" + views.list_text([e for e in views.task_list(root, cfg, local)]))
        return 0
    if command == "run-all":
        pending = sorted(((key, task) for key, task in cfg["tasks"].items()
                          if not args.priority or task.get("priority", "P2") == args.priority),
                         key=lambda pair: (pair[1].get("priority", "P2"), pair[0]))
        completed = {key for key, task in cfg["tasks"].items()
                     if State(safe_path(local, task["id"]), task).data["stage"] == "COMPLETED"}
        pending = [(key, task) for key, task in pending if key not in completed]
        if args.dry_run:
            for key, task in pending:
                stage = State(safe_path(local, task["id"]), task).data["stage"]
                waiting = set(task.get("dependencies", [])) - completed
                progress.say(f"[VERRUN] Batch preview · {key} · {stage}"
                             + (f" · waiting for {', '.join(sorted(waiting))}" if waiting else ""))
            return 0
        if pending and not unattended_execution_available():
            progress.say(f"[VERRUN] Batch stopped at {pending[0][0]}. Unattended candidate checks require enforced "
                         "OS isolation. Run individual tasks in an interactive terminal.")
            return STOPPED
        while pending:
            eligible = next(((key, task) for key, task in pending
                             if set(task.get("dependencies", [])) <= completed), None)
            require(eligible is not None, "Batch has unmet dependencies")
            key, task = eligible
            pending.remove(eligible)
            progress.say(f"[VERRUN] Batch · {key}")
            flags = ["--" + opt for opt in ("subscription-only", "authorize-claude", "retry-agent")
                     if getattr(args, opt.replace("-", "_"), False)]
            if args.pipeline:
                flags += ["--pipeline", args.pipeline]
            result = main(["run", key, "--non-interactive", *flags], root)
            if result or State(safe_path(local, task["id"]), task).data["stage"] != "COMPLETED":
                progress.say(f"[VERRUN] Batch stopped at {key}")
                return result or 1
            completed.add(key)
        return 0

    def find(name):
        return cfg["tasks"].get(name) or next((t for t in cfg["tasks"].values() if t["id"] == name), None)

    if command == "status":
        if args.task and not find(args.task):
            raise Blocked(f"Unknown task: {args.task}. See {cli()} list.")
        if args.task and not args.json:
            _subject[:] = [(root, cfg, find(args.task), args)]
        blocks = []
        kinds = []
        order = {entry["id"]: index for index, entry in enumerate(views.task_list(root, cfg, local))}
        for task in ([find(args.task)] if args.task
                     else sorted(cfg["tasks"].values(), key=lambda item: order[item["id"]])):
            flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
            flow.collect_runs()  # count every finished call, also while a live command waits for an answer
            info = views.status(flow, look(flow), settled=True)
            detail = views.technical(flow) if args.verbose or args.json else None
            blocks.append({**info, "technical": detail} if args.json
                          else views.status_text(info, detail, colour=progress.coloured(sys.stdout)))
            if not args.json and not args.task:
                kinds.append(views.openness(flow, info))
        if args.json:
            emit({"tasks": blocks})
        else:
            if args.task:
                print("\n\n".join(blocks))
            else:
                shown = [text for kind in ("waiting", "open") for text, own in zip(blocks, kinds) if own == kind]
                if shown:
                    print("\n\n".join(shown))
                elif blocks:
                    print("No open tasks.")
                else:
                    print(views.list_text([]))
                if finished := kinds.count("finished"):
                    print(("\n" if shown else "") + views.finished_line(finished))
            section = views.quota_section(local) if not args.task else ""
            if section:
                print("\n" + section)
        return 0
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
        result = diagnostics.snapshot(directory, task["id"])
        emit(result) if args.json else print("\n".join(diagnostics.lines(result)))
        return 0
    if command == "report" and args.compare_commit is not None:
        return compare_commit(root, directory, task, args)
    if command == "reverify":
        return reverify_commit(root, cfg, directory, task, args)
    state = State(directory, task, None if command == "refine" else args.pipeline)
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
            return commit_command(flow, args.message) if command == "commit" else worktree_command(flow, screen, args)
    if command in {"show", "diff"} or dry:
        flow = flow_for(root, cfg, task, state, args)
        return diff(flow, screen, args) if command == "diff" else show(flow, screen, args, dry=dry)
    verbose = getattr(args, "verbose", False)
    if command == "resume" and auto and state.data["stage"] == "BACKLOG":
        # A task that is registered but not refined, or returned there by a new baseline: an automatic resume
        # refines it first, as `new --auto` does, and goes on from the specification.
        code = refine_first(root, cfg, task, state, args, session, typed, auto)
        if code is not None:
            return code
        state = State(directory, task, args.pipeline)
    if command == "close" and not args.delivered_by_hand and views.delivered(state.data) is None:
        print(f"[VERRUN] Pass --delivered-by-hand to record a task you finished yourself, or use {cli()} cancel.",
              file=sys.stderr)
        return 1
    state.command = "cancel" if command == "close" else command  # the lock record names the cancel it ends as
    with state.lock():
        state = State(directory, task, None if command == "refine" else args.pipeline)
        if command in REFUSED_WHEN_DELIVERED and (code := refuse_delivered(state, task)) is not None:
            return code  # before anything is prepared or written, and not a Blocked: that would stop the task
        flow = flow_for(root, cfg, task, state, args)
        if command == "report":
            return report(flow, screen, args)  # before the handlers below: they note an error as a stop of the task
        if command == "approve" and args.lessons:
            require(at_terminal(), "Approving repository lessons requires a human terminal")
            lesson_review.publish(flow, lambda question: affirmative(terminal_answer(question)) and at_terminal())
            return 0
        if auto and flow.data["stage"] == "COMPLETED":
            return auto_result(flow)
        flow.on_stage = lambda: mirror(flow, screen)
        flow.verbose, flow.session = verbose, session
        if auto:
            if auto.person:
                flow.confirm_scope = confirm_scope
                flow.scope_budget = auto.budget
            flow.auto_flags = auto.flags  # every command it prints continues automatically, with the same limit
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
                require(interactive_enabled(cfg, args) and at_terminal(),
                        "resume --from-commit requires an interactive terminal")
                if not flow.providers.subscription:
                    setup_required(SUBSCRIPTION_REASON, typed)
                    return 1
                flow.choose_provider(args.provider, args.model)
                if not flow.adopt(args.from_commit, confirm_import):
                    print("Manual proposal declined. The current attempt is unchanged.")
                    return 1
            except KeyboardInterrupt:
                return 130
            except (VerrunError, OSError, subprocess.SubprocessError) as error:
                print(f"[VERRUN] Cannot import this commit. {error}", file=sys.stderr)
                return 1
        try:
            if command in {"pause", "cancel"}:
                # Before the identity check: stopping a task approves nothing, so it never needs a new
                # baseline first. A change in the source is still found when the task is taken up again.
                if flow.data["stage"] == "COMPLETED":
                    raise Blocked("Task already completed")
                state.move("PAUSED" if command == "pause" else "CANCELLED", "Requested from terminal")
                describe(flow)
                return 0
            if command == "approve" and args.baseline:
                if not flow.data.get("stale"):
                    try:
                        flow.prepare()
                    except Blocked:
                        if not flow.data.get("stale"):
                            raise
                stale = bool(flow.data.get("stale"))  # read before the approval clears it
                if stale:
                    keep_title(flow)  # before the approval can send the task back, so both are saved in one write
                if not approval_boundary(flow, "baseline", verbose=verbose, screen=screen):
                    if stale and flow.data["stage"] == "BACKLOG":
                        sent_back(flow)
                    return 1
                if stale and not auto:
                    flow.note_intervention("person_correction", "A new baseline was approved for a changed source")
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
            if command == "refine" and not flow.data["approvals"]:
                # Nothing approved yet, so drift only means: start the refinement again.
                try:
                    flow.prepare()
                except Blocked:
                    if not flow.data.get("stale"):
                        raise
                    restart_refinement(flow)
            flow.prepare()
            if getattr(args, "recheck", False) and (refusal := flow.recheck_refusal()):
                # A refused flag changes nothing: the task stays where it is, with its budget and approvals.
                print(f"[VERRUN] {refusal}", file=sys.stderr)
                return 1
            if flow.data.get("pending_scope"):
                if command == "approve" and not args.baseline:
                    if not scope_requests.approve(flow, confirm_scope):
                        return 1
                    print(f"Scope approved. Continue with {views.command(flow, 'resume', '--auto')}")
                    return 0
                print(f"Additional scope requires {views.command(flow, 'approve')} before resuming.")
                return STOPPED if auto else 1
            if command == "approve":
                if not approval_boundary(flow, "baseline" if args.baseline else None, verbose=verbose,
                                         screen=screen):
                    return 1
                describe(flow)
                not_committed(flow)
                return 0
            if not flow.providers.subscription:
                setup_required(SUBSCRIPTION_REASON, typed)
                return STOPPED if auto else 0
            if command in {"run", "resume"}:
                try:
                    choice = flow.choose_provider(args.provider, args.model)
                except Blocked as error:
                    # A refused switch changes nothing: the task stays at its checkpoint with its approvals.
                    print(f"[VERRUN] {error}", file=sys.stderr)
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
            if auto and isinstance(flow.quality, Quality):
                if not auto.allow_builds(flow):
                    return STOPPED
                flow.build_terminal = at_terminal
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
                    state.move(flow.data["resume_stage"], "Explicit resume")
                # No engine path resumes an interrupted task, so only a resume --auto typed by the owner is exempt.
                if not auto:
                    flow.note_intervention("takeover", f"{command} of a task that was {was.lower()}")
            if getattr(args, "recheck", False):
                flow.recheck()
                if not auto:  # the engine's own auto_recheck never comes through here
                    flow.note_intervention("person_correction", "--recheck asked for the build checks again")
            if command == "refine" and "refinement" not in flow.data and not before_first_call(
                    flow, root, cfg, local, args):
                return STOPPED if auto else 1
            if command == "refine" or (command == "resume" and flow.data["stage"] == "REFINING"):
                flow.refine(getattr(args, "provider", None), args.pipeline)
                if auto:
                    flow.call_limit = auto.budget(flow)
                    progress.say(f"[VERRUN] {flow.pipeline} · up to {flow.call_limit} model calls for this task")
                if not (command == "resume" and auto):  # an automatic run goes on, and stops where Auto says
                    if not (chained and flow.data.get("refinement", {}).get("outcome") == "ready"):
                        describe(flow, verbose=verbose)
                    return 0
            if command in {"plan", "review-plan"} and not flow.planned():
                # A wrong command is not a reason to stop the task: say what to run instead.
                print(f"[VERRUN] Pipeline {flow.pipeline} has no plan stage. "
                      f"Use: {views.command(flow, 'run', live=True)}", file=sys.stderr)
                return 1
            interactive = interactive_enabled(cfg, args)
            if auto:
                # The approvals are answered by the rules of Auto, so the run goes on as an interactive one does.
                interactive = True
                if direct:
                    print(f"[VERRUN] Automatic run · {progress.shorten(typed)}\n  {AUTO_STOPS}", flush=True)
                unready = (flow.data["stage"] == "BACKLOG" and "it is not refined yet: "
                           + views.command(flow, "refine", live=True)
                           or flow.data["stage"] == "REFINED" and flow.data["refinement"]["outcome"] != "ready"
                           and f"the refinement says {flow.data['refinement']['outcome']}, not ready"
                           or "baseline" in flow.data["approvals"] and flow.data.get("model_calls") is None
                           and "its scope was approved before model calls were counted, so no limit can be kept")
                if unready:
                    describe(flow, verbose=verbose)
                    progress.say(f"\n[VERRUN] Automatic run stopped: {unready}. Nothing was approved.")
                    return STOPPED
                flow.more_calls = auto.more(flow)
                flow.extra_allowed = lambda calls: auto.allows(flow, calls)
            elif interactive:
                flow.more_calls = ask_for_more(flow)
            if interactive and at_terminal():
                flow.confirm_revision = confirm_revision
            if flow.data["stage"] == "REFINED" and not flow.has_approval("baseline"):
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
            if flow.data["stage"] == "COMPLETED" and worktree.exists(root, state.directory, task["id"]):
                print(f"\nThe IDE worktree is still there. Remove it with {views.command(flow, 'worktree', '--remove')}")
            if auto:
                flow.data["runs"] = saved_runs
                code = auto_result(flow, interactive=auto.person)
                not_committed(flow)
                return code
            not_committed(flow)
            return 0
        except KeyboardInterrupt:
            flow.providers.cancel.set()
            if flow.data["stage"] != "COMPLETED":
                # An approved task stays approved: only the commit or the cleanup after it was interrupted.
                state.move("PAUSED", "Interrupted by owner; saved checkpoint, rerun resume")
            describe(flow)
            return 130
        except (Blocked, ProcessFailure) as error:
            # A refused approval leaves the task where it was; drift found by prepare() is already recorded.
            stopped = command != "approve" and flow.data["stage"] not in {
                "COMPLETED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}
            if stopped:
                # A model call the owner has not said yes to is a pause, not a fault: resume asks again.
                stop_stage = ("PAUSED" if isinstance(error, Unauthorized) else
                              "FAILED" if isinstance(error, ProcessFailure) and
                              error.kind in {"process_error", "timeout"} else "BLOCKED")
                if flow.data["stage"] != stop_stage or not flow.data["events"]:
                    state.move(stop_stage, str(error))
            else:
                print(f"[VERRUN] {error}", file=sys.stderr)
            if isinstance(error, ProcessFailure) and error.kind == "quota":
                lifts = getattr(error, "resets_at", None)
                progress.say(f"[VERRUN] {getattr(error, 'provider', None) or 'The provider'} is out of quota"
                             + (f" until {views.epoch(lifts)}, as it reported" if lifts else "")
                             + ". The checkpoint is saved and nothing switches to paid usage.")
            if stopped:
                # Why it stopped and the exact command that continues it. Never let this hide the error.
                try:
                    flow.collect_runs()
                    describe(flow)
                    if signed_out(error):
                        sign_in_required(flow, signed_out(error))
                    if isinstance(error, LimitReached):
                        limit_reached(flow, error)
                except (VerrunError, KeyError, OSError):
                    pass
            if auto and flow.data["stage"] != "FAILED":
                progress.say(f"\n[VERRUN] Automatic run stopped for you: {error}")
                return STOPPED
            return 1
        finally:
            if state.file.exists():
                flow.collect_runs()
                state.save()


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
        print(f"[VERRUN] {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run()
