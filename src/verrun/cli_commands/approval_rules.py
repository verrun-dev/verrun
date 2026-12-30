"""Which approvals an automatic run gives, and why it leaves the others to a person.

`refusal` tries RULES in order on the facts of one pending approval and returns the first reason a person
must give it, or None when the run may give it. `asks_owner` then says whether the owner answers at this
terminal instead. A rule reads nothing but the facts it is handed: `Pending` names them, with plain values
for a test, and `TaskFacts` reads the same ones from a task, each only when a rule asks for it.

A new owner requirement is one function here and one line in RULES. Nothing here asks at a terminal, calls
a model or changes a task: `main.approval_boundary` puts the question and stores the answer.
"""
from dataclasses import dataclass
from functools import cached_property

from .. import call_budget, changed_tests, scope_mentions
from ..policy import approval_points

# An automatic run never approves a task of this risk: a person does. Risk security is approved automatically,
# and still gets its independent security review of the plan and of the candidate, which must end in APPROVED.
PERSON_RISKS = {"deep"}
SCOPE, NEW_BASELINE, FINAL = "baseline", "new source baseline", "final"


@dataclass(frozen=True)
class Pending:
    """One approval an automatic run is about to give, as plain facts. Each default reports nothing."""
    label: str                         # SCOPE, NEW_BASELINE, "plan" or FINAL
    person: bool = False               # the owner sits at this command's terminal
    asked: bool = False                # the owner answers this approval there, because of the risk
    lines: bool = False                # the owner answers the scope approval there, for changed test lines
    risk: str | None = None            # the risk the refinement settled
    scope_warning: str | None = None   # a large scope, or a contract changed together with a migration
    test_updates: bool = False         # the specification changes existing test lines
    contradictions: tuple = ()         # files the specification asks to change that no task may change
    untested_production: bool = False  # production code in the scope and no test file, outside a preserve task
    calls: int | None = None           # calls made and reserved, with the batch shown; None when none is shown
    budget: int | None = None          # the most calls this command allows
    changed_tests: tuple = ()          # new tests that failed in GREEN and were then changed
    commit_offer: bool = False         # a local commit can be made of the candidate
    patch_delivery: bool = False       # the owner chose a patch when the command started


def calls_ahead(flow, planned=None):
    """Model calls of this task that were made, plus the approved ones that have not started yet."""
    made = flow.calls_made()
    allowance = flow.data.get("model_calls")
    if allowance is None:
        return made + len(flow.planned_calls() if planned is None else planned)
    return made + call_budget.unstarted(allowance)


def untested_production(kind, refined, rules):
    """Production work without tests requires a person unless a refactor preserves behavior."""
    preserve = kind == "refactor" and refined.get("verification") == "preserve"
    return not preserve and not refined.get("test_files") and any(
        rules.category(path) == "production" for path in refined.get("implementation_files") or [])


class TaskFacts:
    """Pending as a task has it. A fact is read from the task when a rule first asks for it, so a rule that
    is not reached reads nothing. auto: the run that would approve, for its owner and its call budget."""

    def __init__(self, auto, flow, label, calls, offer, asked, lines):
        self.label, self.person, self.asked, self.lines = label, auto.person, asked, lines
        self.commit_offer = bool(offer)
        self._auto, self._flow, self._shown = auto, flow, calls

    @cached_property
    def risk(self):
        return (self._flow.data.get("refinement") or {}).get("risk")

    @cached_property
    def scope_warning(self):
        return self._flow.scope_warning()

    @cached_property
    def test_updates(self):
        updates = self._flow.test_updates()
        return bool(updates and not approval_points.permits_updates(self._flow.cfg, updates))

    @cached_property
    def contradictions(self):
        return scope_mentions.contradictions(self._flow)

    @cached_property
    def untested_production(self):
        flow = self._flow
        return untested_production(flow.task.get("kind"), flow.data.get("refinement") or {}, flow.cfg["file_rules"])

    @cached_property
    def changed_tests(self):
        return tuple(item["test"] for item in changed_tests.of(self._flow))

    @cached_property
    def calls(self):
        return None if self._shown is None else calls_ahead(self._flow, self._shown)

    @cached_property
    def budget(self):
        return self._auto.budget(self._flow)

    @cached_property
    def patch_delivery(self):
        return bool(self._flow.data.get("patch_delivery"))


def changed_grounds(pending):
    if pending.label == NEW_BASELINE:
        return "the source, the specification or the Verrun rules changed since the last approval"


def unattended_scope(pending):
    """With the owner at the terminal the scope warning is put to them; without, it stops the run."""
    if pending.label == SCOPE and not pending.person:
        return pending.scope_warning


def person_risk(pending):
    if pending.risk in PERSON_RISKS and not pending.asked:
        return f"the task's risk is {pending.risk}, which a person approves"


def changed_test_lines(pending):
    if pending.label == SCOPE and pending.test_updates and not pending.asked and not pending.lines:
        return "the specification changes existing test lines, which a person approves"


def named_outside_scope(pending):
    if pending.label == SCOPE and not pending.asked and (outside := pending.contradictions):
        many = len(outside) > 1
        return (f"{scope_mentions.listed(outside)} {'are' if many else 'is'} named by the specification but "
                f"not in the scope, and no task may change {'them' if many else 'it'} under [classification]")


def production_without_tests(pending):
    if pending.label == SCOPE and not pending.asked and pending.untested_production:
        return "the task changes production code and names no test file, so no test would show the change"


def tests_changed_after_failure(pending):
    """The code failed an earlier version of these tests, and no check tells a wrong test from a wrong change."""
    if pending.label == FINAL and pending.changed_tests:
        return (f"GREEN failed on {changed_tests.listed(pending.changed_tests)} and passed only after the tests were "
                "changed, so a person decides whether the test or the code was wrong")


def over_budget(pending):
    if pending.calls is not None and pending.calls > pending.budget:
        return (f"the task would use {pending.calls} model calls, more than the {pending.budget} "
                "this command allows (--max-calls)")


def nothing_to_commit(pending):
    if pending.label == FINAL and not pending.commit_offer and not pending.patch_delivery:
        return "no local commit can be made of the candidate, so a person decides what happens to it"


# The order the owner hears them in: what ended the earlier approvals first, the budget and the delivery last.
RULES = (changed_grounds, unattended_scope, person_risk, changed_test_lines, named_outside_scope,
         production_without_tests, tests_changed_after_failure, over_budget, nothing_to_commit)


def refusal(pending, rules=RULES):
    """Why this approval is left to a person, or None when the automatic run may give it."""
    for rule in rules:
        if reason := rule(pending):
            return reason
    return None


def asks_owner(*, automatic, risk, lines, label, scope_warning, refused, shown, requested=False):
    """Why the owner answers this approval at the terminal, or None when the automatic run answers it.

    Required questions take precedence over optional --ask-at requests. Any refusal stops both.
    A scope warning or a requested approval needs a visible summary. "own" means a manual command.
    """
    if automatic and risk and not refused:
        return "risk"
    if automatic and lines and label == SCOPE and not refused:
        return "lines"
    if scope_warning and not refused and shown:
        return "scope"
    if automatic and requested and not refused and shown:
        return "requested"
    return None if automatic else "own"
