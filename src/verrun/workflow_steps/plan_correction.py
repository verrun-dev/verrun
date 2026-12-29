"""What happens to a plan that does not fit the approved scope, decided once for the run and for the status.

A pure rule on plain values: nothing here reads a file, asks a question, starts a call or changes a task.
`plan_scope` reads the facts from the task. The run follows the step, and the status words the same step.
"""
from dataclasses import dataclass

REVIEW = "review"              # the plan fits the scope: the independent reviews may start
CORRECT = "correct"            # the planner corrects it, with a call that is already allowed or an answer already saved
ASK = "ask"                    # the same call, beyond the approved ones: the owner says yes to it first
CONFIRM = "confirm"            # an earlier call has an unknown outcome: a person confirms before any new call
RAISE_LIMIT = "raise_limit"    # the call does not fit under the call limit of an automatic run
FRESH_PLAN = "fresh_plan"      # this plan has had its correction and still does not fit: only a new plan can
NEW_BASELINE = "new_baseline"  # no counted calls to correct it with: the scope has to be approved again

# The steps that go through the planner's correction. The call ledger asks, refuses or charges on the way there, and
# a refusal keeps the plan, so a plain resume meets the same step again.
CORRECTIONS = frozenset({CORRECT, ASK, CONFIRM, RAISE_LIMIT})


@dataclass(frozen=True)
class PlanFacts:
    """What the decision may know. Each default reports nothing in the way."""
    conflict: bool                 # the plan would be stopped before review
    counted: bool = True           # the scope is approved together with its model calls
    saved: bool = False            # the correction of this plan is answered and saved: reading it costs no call
    corrected: bool = False        # that answer did not fit the scope either
    unknown_outcome: bool = False  # an interrupted model call that nobody has confirmed
    next_call: str | None = None   # call_budget.next_call for the correction: None, "owner" or "limit"


def decide(facts):
    """The one step for this plan. The order is the order of the gates a correction passes in the run."""
    if not facts.conflict:
        return REVIEW
    if not facts.counted:
        return NEW_BASELINE
    if facts.saved:
        return CORRECT
    if facts.corrected:
        return FRESH_PLAN
    if facts.next_call == "limit":
        return RAISE_LIMIT
    if facts.unknown_outcome:
        return CONFIRM
    return ASK if facts.next_call == "owner" else CORRECT
