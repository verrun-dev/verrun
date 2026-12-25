"""Why a task stopped and which way on is advised, as names: no wording and no command line.

`advised_step` names the step for a task, `stop_code` the stable reason every client reads. `after_stop` orders
the ways on for an interrupted task. `replayed_answer` recognises the engine's own stop notes that say a
plain resume would only replay a saved answer, and `independent_quota` and `other_providers` find the way
round a provider without quota. Each reads nothing but the facts it is handed: `Stop` names them, with
plain values for a test, and `views.StopFacts` reads the same ones from a saved task as they are asked for.

`views` words each name and builds its commands once, so the terminal, --json and the IDE give the same
advice. A new stop reason is one branch in `after_stop`, its code in `stop_code` when clients should tell
it apart, and its wording in `views.following`.
"""
from dataclasses import dataclass
import shlex

from ..core import INTERRUPTED
from ..metrics import exhausted, stop_reason

REPLAYS = "A resume replays this saved answer: add --retry-agent to ask again"  # the engine's own stop wording
RECHECK = ", or --recheck to build the same candidate"
WRONG_LINES = "The implementation writer says that a change of existing test lines approved with the scope is wrong ("
WRONG_LINES_END = " to ask the writer again."
ASKS_ANEW = " Another correction from here would only repeat it. To ask the writer anew: "
ASKS_ANEW_END = ". To change what is asked for, edit "


@dataclass(frozen=True)
class Stop:
    """What the decisions here may know of a task. Each default reports nothing."""
    stage: str
    resume_stage: str | None = None  # the checkpoint an interrupted task goes on from
    reason: str | None = None        # the note of the event that stopped it
    task_id: str = ""
    hand_delivered: bool = False     # cancelled because the owner delivered the change by hand
    drift: bool = False              # the source, the specification or the rules changed after an approval
    pending_scope: bool = False      # a writer asked for more scope and the owner has not answered
    attention: str | None = None     # what a command found wrong before it started
    limit: str | None = None         # "correction" or "plan": blocked at that limit
    budget: object = None            # the call-limit stop of a paused task, when its note is one
    requires_limit: bool = False     # the step that was advised asks the owner for a higher call limit
    approval: str | None = None      # the approval the task waits for


def advised_step(stop):
    """The step advised for a task, by name. What needs the owner comes before how the run stopped.
    "stage": nothing stands in the way, and the task goes on from the stage it is at."""
    if stop.stage == "CANCELLED" and stop.hand_delivered:
        return "finished_by_hand"
    if stop.drift:
        return "baseline"
    if stop.pending_scope:
        return "scope_extension"
    if stop.attention:
        return "attention"
    if stop.stage in INTERRUPTED:
        return after_stop(stop)
    return "stage"


def after_stop(stop):
    """The way on for an interrupted task. The first that applies is the one advised."""
    stage = stop.stage
    if stage == "BLOCKED" and (stop.reason or "").endswith(": quota"):
        return "quota"
    if stage == "BLOCKED" and stop.resume_stage == "BACKLOG":
        return "refine"  # stopped before the request was refined: there is no checkpoint to resume from
    if stage == "PAUSED" and stop.budget:
        return "raise_limit"
    if stop.limit:
        return "limit"
    if replayed_answer(stop):
        return "fresh_answer"
    return "resume" if stage in {"PAUSED", "CANCELLED"} else "fix_and_resume"


def stop_code(stop):
    """The stable reason for clients. The explanation and the commands are kept apart from it."""
    if stop.drift:
        return "baseline_changed"
    if stop.pending_scope:
        return "scope_extension"
    if stop.attention:
        return "attention"
    if stop.limit:
        return f"{stop.limit}_limit"
    if stop.requires_limit:
        return "call_limit"
    if stop.approval:
        return "approval"
    if stop.stage in INTERRUPTED:
        return stop.stage.lower()
    return None


def asks_again(note, task_id, before, after):
    """Whether a command saved in a stop note is `<one launcher> resume <this task> --retry-agent`, nothing more.

    The launcher is whatever Verrun was started by when the note was written (./verrun, verrun, a quoted engine
    path), so it need not be today's. It is only checked to be one shell word; it is never run or shown.
    """
    _, opening, remainder = note.rpartition(before)
    fragment, closing, _ = remainder.partition(after)
    if not opening or not closing:
        return False
    launcher, tail, rest = fragment.rpartition(f" resume {task_id} --retry-agent")
    if not tail or rest or not launcher.isprintable() or launcher != launcher.strip():
        return False
    try:
        words = shlex.split(launcher)
    except ValueError:  # an unfinished quote
        return False
    return len(words) == 1 and bool(words[0]) and not words[0].startswith("-")


def replayed_answer(stop):
    """Which saved answer a plain resume would only replay, read from the engine's own stop note, or None.

    "refinement": a refused change of existing test lines. "writer": a writer that proposed no change, and
    "writer_or_recheck" where the note also offers to build the same candidate again. "approved_lines": the
    writer calls lines approved with the scope wrong. "refused_again": a refused proposal was sent again.
    The stop is recognised by its exact wording and stage. A command in the note is checked, never used.
    """
    stage = stop.resume_stage
    if stop.stage != "BLOCKED" or stage not in {"REFINING", "IMPLEMENTATION", "TEST_IMPLEMENTATION"}:
        return None
    reason = stop.reason or ""
    if stage == "REFINING":
        return "refinement" if reason.endswith(". " + REPLAYS) else None
    if stop_reason({"note": reason}) == "writer_no_changes" and REPLAYS in reason:
        return "writer_or_recheck" if stage == "IMPLEMENTATION" and RECHECK in reason else "writer"
    if (stage == "IMPLEMENTATION" and reason.startswith(WRONG_LINES) and reason.endswith(WRONG_LINES_END)
            and asks_again(reason, stop.task_id, " --baseline, or ", WRONG_LINES_END)):
        return "approved_lines"
    if reason.startswith("No progress: ") and asks_again(reason, stop.task_id, ASKS_ANEW, ASKS_ANEW_END):
        return "refused_again"
    return None


def last_quota_failure(runs):
    """The latest call of this task that a provider refused for quota, or {}."""
    return max((run for run in runs if run.get("failure_kind") == "quota"),
               key=lambda run: run.get("finished_at", ""), default={})


def quota_returned(quota, failed_at, now):
    """A refusal without a known reset needs newer positive evidence before suggesting another call."""
    observed = quota.get("observed_at") or ""
    if quota.get("status") == "allowed":
        return observed > failed_at
    reset = quota.get("resets_at")
    return quota.get("status") == "rejected" and bool(reset) and reset <= now and observed >= failed_at


def independent_quota(providers, latest, spent, now, label):
    """For a pipeline that keeps its configured roles: ("wait_until", reset), ("lifted", None) or ("wait", None).

    label: the stop note without its ": quota". A refusal before the call names the provider there; after a
    call the provider is the one of the refused run."""
    before_call = label in providers
    quota = latest.get(label if before_call else spent.get("provider"), {})
    if reset := exhausted(quota, now):
        return "wait_until", reset
    if quota_returned(quota, "" if before_call else spent.get("finished_at") or "", now):
        return "lifted", None
    return "wait", None


def other_providers(providers, latest, spent, now):
    """The configured providers a task can go on with, sorted, and when the exhausted ones reset."""
    available, resets = [], []
    for name in sorted(providers):
        quota = latest.get(name, {})
        if lifts := exhausted(quota, now):
            resets.append(lifts)
            continue
        if name == spent.get("provider") and not quota_returned(quota, spent.get("finished_at") or "", now):
            continue
        available.append(name)
    return available, resets
