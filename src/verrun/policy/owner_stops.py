"""Which questions to the owner a chosen strictness removes, and which it can never remove.

An automatic run refuses an approval when one of the rules in `cli_commands.approval_rules.RULES` gives a
reason. Under looser gates some of those reasons are the owner's own earlier choice, not a blocker: a
scope the owner allowed to be that large, or changed test lines the owner allowed. `waived` names those
rules for one pending approval, and `remaining` returns the rules that still apply.

A rule is named by its function name, so this module imports nothing from the command layer. Every rule
belongs to WAIVABLE or to ALWAYS; `unclassified` reports one that belongs to neither, so a new rule is a
decision and not an accident.
"""
from .strictness import FILE_CEILING, TEST_UPDATE_CEILING

# What stops a run under every profile: the outcome is unknown, the grounds changed, the task contradicts
# its own scope, no test would show the change, the budget is spent, or nothing can be delivered.
ALWAYS = {
    "changed_grounds": "the source, the specification or the rules changed after an approval",
    "person_risk": "a task of deep risk is approved by a person",
    "named_outside_scope": "the specification names a file no task may change",
    "production_without_tests": "production code would change with no test to show it",
    "tests_changed_after_failure": "a test was changed after the code failed it",
    "over_budget": "the run would exceed its limit of model calls",
    "nothing_to_commit": "there is no candidate to deliver",
}
WAIVABLE = {
    "unattended_scope": "a scope larger than the review limit",
    "changed_test_lines": "changes to existing test lines",
}


def _within(count, limit):
    return isinstance(count, int) and not isinstance(count, bool) and 0 < count <= limit


def waived(gates, *, files=None, only_size=False, test_updates=None):
    """Names of the rules this approval may skip under `gates`.

    files: the number of paths in the scope. only_size: the scope warning is about that number and nothing
    else. The same rule also carries warnings about deletions, moved tests, the build file and a contract
    changed with a migration, and those stay the owner's: a caller that does not know leaves it out.
    test_updates: the number of changed places in existing tests.
    Only an autonomous run waives anything, only inside the limits the owner set, and never without a count.
    """
    if gates.approvals != "autonomous":
        return frozenset()
    names = set()
    if only_size is True and _within(files, min(gates.max_files, FILE_CEILING)):
        names.add("unattended_scope")
    if _within(test_updates, min(gates.max_test_updates, TEST_UPDATE_CEILING)):
        names.add("changed_test_lines")
    return frozenset(names)


def remaining(rules, names):
    """`rules` without the waived ones, in the same order. Only a rule in WAIVABLE is ever dropped."""
    drop = frozenset(names) & frozenset(WAIVABLE)
    return tuple(rule for rule in rules if rule.__name__ not in drop)


def unclassified(rules):
    """Rules that are neither waivable nor permanent. An empty tuple when every rule is accounted for."""
    known = frozenset(ALWAYS) | frozenset(WAIVABLE)
    return tuple(rule.__name__ for rule in rules if rule.__name__ not in known)


def route_change_asks_owner(gates):
    """Whether moving a task from the pipeline without a plan to the one with a plan is asked of the owner.

    The move adds checks and removes none, so an autonomous run makes it and says so.
    """
    return gates.approvals != "autonomous"


def between_parts_asks_owner(gates):
    """Whether the owner confirms each part of an ordered series before the next one starts."""
    return gates.approvals == "manual"
