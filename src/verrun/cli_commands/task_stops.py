"""How a command that holds a task's lock ends the task's run: on request, on an interrupt or on a failure.

The decisions live here: whether an error stops the task or only the command, which stage the stop is
recorded as, and what the owner is told about a limit, a sign-in or a task an automatic run cannot start.
`main.py` keeps the lock, the save on the way out, the exit codes and every question to the owner.

Nothing here asks a question, starts a model call or reads the terminal.
"""
import sys

from .. import progress, ui
from ..call_budget import Unauthorized
from ..cli import cli
from ..core import Blocked
from ..providers import NAMES, ProcessFailure, SignInRequired
from ..rules import RulesChanged
from ..source_requirements import SourceRequired

# A task waiting for the owner, or done, stays where it is whatever a command on it runs into.
KEPT_STAGES = {"COMPLETED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}


def _event_code(error):
    code = getattr(error, "code", None)
    if isinstance(code, str) and code:
        return code
    if isinstance(error, ProcessFailure) and error.kind:
        return error.kind
    if isinstance(error, SignInRequired):
        return "authentication"
    return None


def _record_event_code(flow, code):
    if code and flow.data["events"]:
        flow.data["events"][-1]["code"] = code
        flow.state.save()


def request_stop(flow, command):
    """Pause or cancel as the owner typed it. Stopping approves nothing, so no baseline is checked first."""
    if flow.data["stage"] == "COMPLETED":
        raise Blocked("Task already completed")
    flow.state.move("PAUSED" if command == "pause" else "CANCELLED", "Requested from terminal")
    _record_event_code(flow, "owner")


def record_interrupt(flow):
    """Ctrl-C: stop the provider, and pause the task at its saved checkpoint unless it is already approved. At the
    question about changed rules nothing runs, so it is a no."""
    flow.providers.cancel.set()
    if flow.data["stage"] != "COMPLETED" and not flow.rules_changed:
        # An approved task stays approved: only the commit or the cleanup after it was interrupted.
        flow.state.move("PAUSED", "Interrupted by owner; saved checkpoint, rerun resume")
        _record_event_code(flow, "owner")


def stops_task(flow, command, error):
    """Whether the error stops the task, and not only this command.

    A refused approval leaves the task where it was; drift found by prepare() is already recorded. A missing
    prerequisite can be tried again, changed rules wait for the owner, and so does a task that already did."""
    return (command != "approve" and not isinstance(error, (SourceRequired, RulesChanged))
            and flow.data["stage"] not in KEPT_STAGES)


def stop_stage(error):
    """The stage a stop is recorded as. A model call the owner has not said yes to is a pause, not a fault:
    resume asks again. Only a process that broke or timed out has failed."""
    if isinstance(error, Unauthorized):
        return "PAUSED"
    if isinstance(error, ProcessFailure) and error.kind in {"process_error", "timeout"}:
        return "FAILED"
    return "BLOCKED"


def record_failure(flow, command, error):
    """Record the stop the error means for the task, or print it when only the command failed.

    Returns whether the task was stopped. The same stop is never recorded twice."""
    stopped = stops_task(flow, command, error)
    if stopped:
        stage = stop_stage(error)
        if flow.data["stage"] != stage or not flow.data["events"]:
            flow.state.move(stage, str(error))
            _record_event_code(flow, _event_code(error))
    else:
        print(f"{ui.error_tag()} {error}", file=sys.stderr)
    if isinstance(error, ProcessFailure) and error.kind == "quota":
        from .. import views
        lifts = getattr(error, "resets_at", None)
        progress.say(f"[VERRUN] {getattr(error, 'provider', None) or 'The provider'} is out of quota"
                     + (f" until {views.epoch(lifts)}, as it reported" if lifts else "")
                     + ". The checkpoint is saved and nothing switches to paid usage.")
    return stopped


def unready_for_auto(flow):
    """Why an automatic run cannot start on the task as it is, or a false value when it can."""
    from .. import views

    return (flow.data["stage"] == "BACKLOG" and "it is not refined yet: "
            + views.command(flow, "refine", live=True)
            or flow.data["stage"] == "REFINED" and flow.data["refinement"]["outcome"] != "ready"
            and f"the refinement says {flow.data['refinement']['outcome']}, not ready"
            or "baseline" in flow.data["approvals"] and flow.data.get("model_calls") is None
            and "its scope was approved before model calls were counted, so no limit can be kept")


def signed_out(error):
    """The provider whose sign-in is missing or expired, when that is what stopped the task."""
    if isinstance(error, SignInRequired) or isinstance(error, ProcessFailure) and error.kind == "authentication":
        return getattr(error, "provider", None)
    return None


def step_name(flow):
    from .. import views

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
    from .. import views

    progress.say("\n".join(["", "[VERRUN] Authentication required", "", f"  Provider   {NAMES.get(provider, provider)}",
                            f"  Task       {flow.task['id']}", f"  Stage      {step_name(flow)}", "",
                            "The task, its approvals, the candidate and earlier build results are saved. Nothing "
                            "switches to paid usage or to another provider.", "", "Run:", f"  {cli()} setup", "",
                            "Continue:", f"  {views.command(flow, 'resume', live=True)}"]))
