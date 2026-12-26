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


def security_approved(data: dict) -> bool:
    """A saved security verdict is reusable only for the same verified candidate."""
    saved = data.get("security_final_review")
    binding = saved.get("binding") if isinstance(saved, dict) else None
    candidate = data.get("verified_candidate")
    return bool(isinstance(binding, dict) and saved.get("verdict") == "APPROVED"
                and isinstance(candidate, str) and candidate and binding.get("diff_hash") == candidate)


def implementer(files, file_rules) -> str:
    """The documentation writer handles scopes consisting solely of writable documents."""
    return "documentation" if files and all(file_rules.writable_documentation(p) for p in files) else "developer"


def next_roles(
    stage: object,
    *,
    planned: bool,
    security: bool,
    pending_implementation: bool = False,
    security_approved: bool = False,
    scope: dict | None = None,
    file_rules=None,
) -> list[str]:
    """The roles of the next model call at `stage`, empty when the next step is a build check or the owner's."""
    if stage in {"BACKLOG", "REFINING"}:
        return ["refiner"]
    if stage in {"REFINED", "PLANNING"} and planned:
        return ["planner"]
    if stage in PLAN_REVIEW_STAGES:
        return plan_review_roles(security)
    if stage == "CHANGES_REQUIRED":
        return ["orchestrator"]
    if stage in {"REFINED", "PLANNING", "TEST_IMPLEMENTATION", "IMPLEMENTATION"}:
        # write_tests advances straight to the implementation writer for an explicitly empty test scope.
        detail = scope or {}
        if stage != "IMPLEMENTATION" and detail.get("test_files") != []:
            if stage != "TEST_IMPLEMENTATION" or not pending_implementation:
                return ["test_writer"]
            return ["test_writer", implementer(detail.get("implementation_files"), file_rules)]
        return [implementer(detail.get("implementation_files"), file_rules)]
    if stage == "FINAL_REVIEW":
        return final_review_roles(security, security_approved)
    return []
