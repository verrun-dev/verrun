"""A task without a plan that needs existing test lines changed starts again on the route with a plan.

Existing test lines change only after a plan and its independent reviews. The owner approves the exact lines and
the new route in one answer. The attempt so far is archived, never deleted, and nothing in it counts as proof later.
"""
from copy import copy
import json

from . import call_budget
from .cli import cli
from .core import Blocked, json_sha, now, require, writer_edits
from .rules import OWNER
from .state_reset import reset_for_new_baseline

# What a request the owner declines leaves for the next call of the stage that made it, and what that call does.
DECLINED = {"TEST_IMPLEMENTATION": ("red_feedback", "the tests are written without changing them"),
            "IMPLEMENTATION": ("correction_reason", "the writer of the change is asked to keep them passing")}


def proposal(flow, detail):
    """The task as it would be on the route in detail. Refuses a route its models or its provider choice rule out.

    Works on copies: until start() the task and its saved state are as they were."""
    fresh = copy(flow)
    fresh.task, fresh.data, fresh.state = dict(flow.task), dict(flow.data), copy(flow.state)
    fresh.state.data = fresh.data
    fresh.pipeline = fresh.data["pipeline"] = detail["pipeline"]
    fresh.data["refinement"] = detail
    fresh.configure_scope(detail)
    try:
        fresh.choose_provider()
        fresh.planned_calls()
    except Blocked as error:
        raise Blocked(f"A change of existing test lines needs pipeline {fresh.pipeline}. {error}") from error
    return fresh


def calls_line(flow, fresh):
    """What was used, what the new route plans, and whether the limit of this command has room for it."""
    planned = {}
    for call in fresh.planned_calls():
        planned[call["stage"]] = planned.get(call["stage"], 0) + 1
    used, new = flow.calls_made(), sum(planned.values())
    limit = flow.scope_budget(fresh) if flow.scope_budget else flow.call_limit
    text = (f"{used} used, {new} new ({', '.join(f'{stage} {count}' for stage, count in planned.items())}), "
            f"{used + new} in all when nothing has to be corrected.")
    if limit is None:
        return text
    return f"{text} The limit is {limit}" + ("." if used + new <= limit else ", too low for all of them: the task "
                                             "then stops and waits for a higher --max-calls.")


def question(flow, fresh, additions):
    """additions: the requested files and exact lines, as every scope request shows them."""
    data, pipeline = flow.data, fresh.cfg["pipelines"][fresh.pipeline]
    reviews = ("by separate providers" if pipeline.get("independence", "provider") == "provider"
               else "in separate sessions, not separate providers")
    dropped = sorted({*writer_edits(data), *(data.get("set_aside") or {})})
    reason = data.get("correction_reason") or ""
    # Only a failed build is reported in these words. What a reviewer wrote never counts as a build result.
    failed = [line[:200] for line in reason.splitlines() if line.startswith("Failed test: ")
              and reason.startswith("Quality checks failed: ")]
    if len(failed) > 5:
        failed[5:] = ["More tests failed"]
    build = ("\n" + " " * 14).join(failed) or "No build has shown that these lines fail"
    return "\n".join([
        f"\n{flow.task['id']} · A change of existing test lines, which pipeline {flow.pipeline} cannot make",
        *additions, "",
        f"  Approved    {data['refinement']['title']}",
        f"  Last build  {build}",
        "  Decide      Yes only if what you approved makes the old lines wrong. If they still hold, the change is",
        "              wrong: answer no, and you can send it back to its writer.",
        f"  Pipeline    {flow.pipeline} → {fresh.pipeline}, reviews {reviews}",
        "  Dropped     " + (f"{', '.join(dropped)}, their build results and reviews. A copy stays in "
                            f"{flow.shown('history')}" if dropped else "Nothing: no file is written yet"),
        f"  Model calls {calls_line(flow, fresh)}",
        "  Then        Plan, plan reviews, tests, builds and final review are all made from the start.", "",
        "Change exactly these test lines and start again with a plan? [y/N] "])


def ask(flow, detail, additions, pending, confirm):
    """Whether the owner says yes to the exact lines and the route in detail. Without a yes no work is dropped."""
    if confirm(question(flow, proposal(flow, detail), additions)):
        return True
    keep_lines(flow, pending, confirm)
    return False


def start(flow, detail, pending):
    """The owner said yes. One write replaces the saved state, so a stop before it leaves the request waiting."""
    fresh = proposal(flow, detail)
    old, data = flow.data, fresh.data
    archive = flow.artifact(f"history/{json_sha(old)}.json", json.dumps(old, indent=2))["path"]
    reset_for_new_baseline(data)
    del data["pending_scope"]
    if "automatic" in pending:
        data["automatic_changelog"] = True
    data["policy_hash"] = fresh.policy_hash()
    data["scope_extensions"] = [*old.get("scope_extensions", []), {
        **pending, "actor": OWNER, "at": now(), "previous": old["approvals"],
        "route": {"from": flow.pipeline, "to": fresh.pipeline}, "archive": archive}]
    data["approvals"] = {"baseline": {"binding": fresh.approval_value("baseline"), "at": now(), "actor": OWNER}}
    note = (f"Owner approved changed test lines and pipeline {flow.pipeline} → {fresh.pipeline}. "
            f"The earlier attempt is in {archive}")
    data["events"] = [*old["events"], {"from": old["stage"], "to": "PAUSED", "at": now(), "note": note}]
    data.update(stage="PAUSED", resume_stage="REFINED")
    fresh.write_context()
    call_budget.grant(fresh, fresh.planned_calls())
    flow.pipeline = fresh.pipeline
    flow.state.data = flow.data = data
    flow.configure_scope(data["refinement"])


def keep_lines(flow, pending, confirm):
    """The other answer to the same question: the old lines hold and the change is wrong. No call starts here."""
    data = flow.data
    stage = data["resume_stage"]
    field, then = DECLINED.get(stage, (None, "the final review is made again"))
    paths = ", ".join(sorted({item["path"] for item in pending["request"]["updates"]}))
    if not confirm(f"\nNothing has changed. If you keep the existing lines of {paths}, this request is dropped. "
                   f"When you resume, {then}.\nKeep them? Enter leaves the request waiting. [y/N] "):
        return
    require(pending == data.get("pending_scope"), "Scope request changed during confirmation")
    decision = (f"The owner keeps the existing lines of {paths}: they still say what is wanted, and a change that "
                "makes them fail is wrong. Do not ask to change them again.")
    if field:
        data[field] = "\n\n".join(filter(None, (data.get(field), decision)))
    del data["pending_scope"]
    flow.note_intervention("person_correction", f"Kept the existing lines of {paths}", save=False)
    flow.state.move(stage, f"Owner kept the existing lines of {paths}")
    flow.state.move("PAUSED", f"Existing test lines kept. With {cli()} resume {flow.task['id']} --auto, {then}")
