"""Which roles make the next model call at each workflow stage: one pure rule for every reader.

The workflow (plan reviews), the status view (next model) and the batch queue preview
(`run-all --dry-run --json`) all ask this module, so a security reviewer that the engine will call
is never left out of what a reader checks for consent, quota or a known model.

Inputs are plain values. Whether a task needs a security review is decided by the caller from
`rules.Rules.security_review` (the approved risk), so the policy stays in the guarded rules and is
not restated here. Nothing is imported from the engine, read from disk, or asked.
"""

PLAN_REVIEW_STAGES = frozenset({"PLAN_READY", "PLAN_REVIEW"})


def plan_review_roles(security: bool) -> list[str]:
    """The independent plan reviewers: the security reviewer joins when the task needs a security review."""
    return ["architect", "tester", *(["security_reviewer"] if security else [])]


def final_review_roles(security: bool, security_approved: bool = False) -> list[str]:
    """The final reviewers still to call. An approved security review of this candidate is not asked again."""
    if security and not security_approved:
        return ["security_reviewer", "code_reviewer"]
    return ["code_reviewer"]


def next_roles(
    stage: object,
    *,
    planned: bool,
    security: bool,
    pending_implementation: bool = False,
    security_approved: bool = False,
) -> list[str]:
    """The roles of the next model call at `stage`, empty when the next step is a build check or the owner's."""
    if stage in {"BACKLOG", "REFINING"}:
        return ["refiner"]
    if stage in {"REFINED", "PLANNING"}:
        return ["planner"] if planned else ["test_writer"]
    if stage in PLAN_REVIEW_STAGES:
        return plan_review_roles(security)
    if stage == "CHANGES_REQUIRED":
        return ["orchestrator"]
    if stage == "TEST_IMPLEMENTATION":
        # A mixed final review: the implementation writer follows the test writer.
        return ["test_writer", "developer"] if pending_implementation else ["test_writer"]
    if stage == "IMPLEMENTATION":
        return ["developer"]
    if stage == "FINAL_REVIEW":
        return final_review_roles(security, security_approved)
    return []
