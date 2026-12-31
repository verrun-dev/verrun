"""The wording of the four approvals: a new baseline, the scope, the plan and the verified result.

`views.approval_summary` is the entry. It decides whether a summary may be shown at all: it reads the
source identity, the exported diff and the approved test updates, and declines when one does not match the
binding. What is here turns those facts into the labelled rows the owner reads, one function per approval,
each returning its heading and its rows in order. `render` makes the text from them.

Nothing here decides an approval. The functions take what they show as arguments,
`command` and `mention_lines` among them, so this module imports nothing from `views`.
"""
import json

from .. import changed_tests, lessons
from ..candidate_views import (candidate_text, changes, gate_lines, latest_gates, note_lines, returned_text, review_lines,
                               source_changes)
from ..core import Blocked, json_sha
from ..log_safety import redact_history
from ..policy.owner_review import owner_review_only
from ..progress import BOLD, BOLD_YELLOW
from ..providers import redact
from ..status_views import rows, when
from ..verification import TESTS_FIRST

AUTO_RESULT = "This run can approve the verified result. No merge or push."

# What each kind of verification promises, as the scope approval says it.
PROOF = {"red": "new tests must fail before the fix (RED), then everything passes (GREEN)",
         "green": "the full build passes (GREEN)",
         "preserve": "preserve the baseline test inventory in GREEN. Any added tests must also pass "
                     "on the original source"}


def relocation_lines(scope):
    def label(loc):
        return f"{loc['module']} / {loc['group']} / {loc['owner']}.{loc['method']}"

    if scope.get("delete_files"):
        yield "Delete from the candidate: " + ", ".join(scope["delete_files"])
    for move in scope.get("test_moves", []):
        yield f"Move test: {label(move['from'])} -> " + ", ".join(map(label, move["to"]))


def lesson_lines(data, binding):
    """Show the pool bound to this task. Never substitute the checkout's current advice."""
    pinned = data.get("lesson_context")
    if not pinned:
        return []
    hidden = "Repository lessons unavailable for this approval."
    if (not isinstance(pinned, list) or len(pinned) > lessons.MAX_ACTIVE_LESSONS
            or json_sha(pinned) != binding.get("lesson_context_sha256")):
        return [hidden]
    lines = ["Repository lessons for this task (untrusted advice). Each role can receive up to five matches."]
    for item in pinned:
        try:
            card = lessons.validate_lesson(item)
        except (Blocked, ValueError):
            # Validation errors can themselves quote untrusted input.
            lines.append(hidden)
            continue
        line = f"  [{card['id']}] {', '.join(card['roles'])} · {card['title']} · {card['rule']}"
        lines.append(line if redact(redact_history(line)) == line else hidden)
    return lines


def automatic_scope(flow, name, binding, calls, existing, *, file_name, mention_lines):
    """The short scope approval of an automatic run that changes existing test lines.

    The owner has already accepted the automatic budget. Highlight the exact exceptions
    while keeping the approved files and the size of the planned batch visible."""
    scope = binding["scope"]
    paths = ", ".join(map(file_name, scope["test_files"] + scope["implementation_files"]))
    return "\n".join([f"{name} · {binding['pipeline']} · {binding['risk']} · {scope['verification']}",
                      f"Scope · {paths}", *relocation_lines(scope), *mention_lines(flow),
                      *lesson_lines(flow.data, binding), *existing,
                      f"Approving also says yes to these {len(calls)} model calls within the task limit."])


def new_baseline(data, binding, current, show, existing):
    """A changed source, specification or rule set: why the earlier approvals ended, and what a new one keeps.

    `current` is the source identity the caller has just held to the binding."""
    old = data.get("baseline", {})
    reasons = []
    if binding["policy_hash"] != data.get("policy_hash"):
        reasons.append("Verrun rules changed: a controller module that enforces approvals, a policy or "
                       "instruction file, or the gate and scope configuration.")
    if binding["task_hash"] != data.get("task_hash"):
        reasons.append("The specification changed.")
    if binding["baseline_commit"] != old.get("commit"):
        reasons.append(f"Git moved from commit {str(old.get('commit'))[:10]} to {binding['baseline_commit'][:10]}.")
    differing = source_changes(old.get("manifest", {}), current["manifest"])
    if differing:
        reasons.append(f"Source files in scope changed ({len(differing)}):")
        reasons += [f"  {letter} {path}" for letter, path in differing[:20]]
        if len(differing) > 20:
            reasons.append(f"  and {len(differing) - 20} more")
    if not reasons:
        reasons.append("The saved state no longer matched its recorded evidence.")
    kept = ["The refined specification and its scope, so no new refine call.",
            "Saved agent results are reused where their inputs are unchanged."]
    pairs = [("Why", ["An approval is tied to the exact source, specification and Verrun rules it was given for.",
                      *reasons]),
             ("You approve", [f"The working tree as it is now as the new starting point: commit "
                              f"{binding['baseline_commit'][:10]}, {len(current['manifest'])} files in scope.",
                              f"Specification: {show}", *relocation_lines(binding.get("scope", {})), *existing]),
             ("Kept", kept),
             ("Reset", "Earlier scope, plan and final approvals, plan reviews and candidate edits of this task."),
             ("Then", "Planning starts from this baseline.")]
    return "New baseline approval", pairs


def scope(flow, binding, show, existing, *, file_name, mention_lines, ask_at=()):
    """What the task is and which files it may touch, before anything is planned or written."""
    data = flow.data
    granted = binding.get("scope")
    personal = owner_review_only(getattr(flow, "cfg", {}), data)
    pairs = [("Why", "Nothing is planned or written before you accept what the task is and which files it may touch.")]
    subject = [f"Specification: {flow.spec_path.relative_to(flow.root).as_posix()}  (read it: {show})"]
    if granted:
        subject += [f"Test files: {', '.join(map(file_name, granted['test_files'])) or 'none'}",
                    f"Implementation files: {', '.join(map(file_name, granted['implementation_files']))}",
                    "Verification: " + PROOF[granted["verification"]],
                    f"Risk {binding['risk']} · pipeline {binding['pipeline']} · "
                    + ("you are the only final reviewer" if personal else
                       "reviews by separate providers" if binding["review_independence"] == "provider"
                       else "reviews in separate sessions, not separate providers")]
    subject += list(relocation_lines(granted or {}))
    subject += mention_lines(flow)
    title = data.get("refinement", {}).get("title")
    if title:
        subject.append(f"Commit title: {title}")
    subject.append(f"Source: commit {binding['baseline_commit'][:10]} plus the working tree as it is now "
                   f"({len(data['baseline']['manifest'])} files in scope)")
    subject += lesson_lines(data, binding)
    subject += existing
    if flow.planned():
        after = ["The plan is drafted and reviewed independently.",
                 "This run can approve the reviewed plan. Decisions only you can make still stop the run."
                 if flow.auto and "plan" not in ask_at else "You approve the plan before any code is written."]
    elif personal:
        after = ["Tests and implementation follow the specification. You review the diff after GREEN."]
    else:
        after = [f"Pipeline {binding.get('pipeline', flow.pipeline)} has no plan stage: tests and the change are "
                 "written from this specification,",
                 "verified by the same build checks and reviewed independently.",
                 AUTO_RESULT if flow.auto and "final" not in ask_at
                 else "This is the only approval before you approve the verified result."]
    pairs += [("You approve", subject), ("Kept", "No earlier approval is affected."), ("Then", after)]
    return "Scope approval", pairs


def _plan_checks(scope):
    if scope["verification"] == "preserve":
        # Moving tests alone doesn't require a characterisation build.
        before = "Characterisation tests must pass on the original code. " if scope["test_files"] else ""
        if scope.get("test_moves"):
            before = "Any added tests must pass on the original code. "
        return before + "After implementation, GREEN checks the baseline test inventory before final review."
    if not scope["test_files"]:
        return "Implementation, GREEN check and final review run."
    if scope["verification"] == "red":
        return "Tests, RED check, implementation, GREEN check and final review run."
    return "Tests, implementation, GREEN check and final review run."


def plan(flow, binding, *, command, ask_at=()):
    """The plan the independent reviews approved, with their verdicts and the notes the writers get."""
    data = flow.data
    text = flow.read_artifact(data["plan"])
    reviews = data["reviews"].get(data.get("plan_review_round", "rereview"), {})
    roles = sorted(binding["re_reviews"])
    personal = owner_review_only(getattr(flow, "cfg", {}), data)
    verdicts = [f"{role} {reviews[role]['verdict']}{returned_text(reviews[role])}" for role in roles]
    notes = [line for role in roles for line in (
        *([f"Report of the {role}: {flow.shown(reviews[role]['artifact']['path'])}"]
          if reviews[role].get("returned_verdict") else []),
        *note_lines(f"Notes from the {role}, which the writers get", reviews[role]))]
    pairs = [("Why", ["Tests and code are written only from a plan you have accepted.",
                      "The independent reviews approved exactly this plan."]),
             ("You approve", [f"The plan, {len(text.splitlines())} lines  (read it: {command(flow, 'show', '--plan')})",
                              "Reviews: " + " · ".join(verdicts), *notes]),
             ("Kept", f"Your scope approval of {when(data['approvals']['baseline']['at'])}."),
             ("Then", ["The writers implement the plan. After GREEN, you review and approve the candidate."]
              if personal else [_plan_checks(binding["scope"]),
                       AUTO_RESULT if flow.auto and "final" not in ask_at
                       else "You approve the result before the task completes."])]
    return "Plan approval", pairs


def planned_but_unchanged(data, binding, diff, file_name):
    """Only the current plan can promise edits. Permission alone is not a promise."""
    record = data.get("plan_files") or {}
    if not binding.get("plan_hash") or record.get("plan_sha256") != binding["plan_hash"]:
        return []
    declared = {item["path"] for item in record["files"]}
    changed = {item["path"] for item in changes(diff)}
    scope = binding["scope"]
    missing = [path for key in ("implementation_files", "test_files") for path in scope[key]
               if path in declared and path not in changed]
    if not missing:
        return []
    return ["Planned but unchanged: " + ", ".join(map(file_name, missing)),
            "Check that the requested behavior is covered before you use this change."]


def changed_after_failure(flow, command):
    """GREEN proves the tests it ran. A failure that was answered in the tests is for the owner to judge."""
    lines = []
    for item in changed_tests.of(flow):
        lines += [f"Failed in GREEN. {changed_tests.what_changed(item)}: {item['test']}", "  " + item["message"],
                  f"  Why the tests were changed: {flow.shown(item['report'])}"]
    if lines:
        lines += ["Only the specification says whether the test or the code was wrong.",
                  f"If it was the code, decline: {command(flow, 'worktree')} says how to hand in a corrected commit."]
    return lines


def final(flow, binding, diff, updates, *, command, file_name, colour):
    """The verified candidate: what changed, which checks and reviews it passed, and what approving does.

    `diff` is the exported diff the caller has just held to the binding."""
    data = flow.data
    checks = gate_lines([gate for gate in latest_gates(data, binding["diff_hash"]).values()
                         if gate["gate"] != TESTS_FIRST])
    # Only an accepted RED locks the test text. A check name such as CREDIT proves nothing about RED.
    if data.get("red_test_text") and flow.red_route():
        checks.insert(0, "new tests failed before the fix (RED)")
    path = (flow.state.directory / data["exported_diff"]["path"]).relative_to(flow.root).as_posix()
    reason = ("The build checks passed. You are the only final reviewer." if binding.get("final_review_skipped")
              else "The candidate passed the build checks and an independent review.")
    pairs = [("Why", [reason,
                      "Approving completes the task. It does not apply anything to your working tree."]),
             ("You approve", ["The verified candidate: " + candidate_text(data, diff)[0],
                              *("  " + line for line in candidate_text(data, diff, colour=colour)[1:]),
                              *(["Existing test lines changed as approved with the scope: "
                                 + ", ".join(dict.fromkeys(item["path"] for item in updates))] if updates else []),
                              *changed_after_failure(flow, command),
                              *planned_but_unchanged(data, binding, diff, file_name),
                              "Checks:", *("  " + line for line in checks or ["see the report"]),
                              *review_lines(data, binding),
                              f"See the diff: {command(flow, 'diff')}  (in your diff viewer: add --open)"]),
             ("Kept", "Your scope and plan approvals." if flow.planned() else "Your scope approval."),
             ("Then", f"The task is completed. Apply {file_name(path)} yourself when you want it.")]
    return "Final approval", pairs


def model_calls(calls, lines, *, automatic=False, bounds=None):
    """The row that says which model calls a scope approval also says yes to. `lines` words each of them."""
    count = f"{len(calls)} model call{'s' * (len(calls) != 1)}"
    extra = ("Extra calls can run automatically within the approved scope and call limit. "
             "Only you can raise the limit." if automatic else "Any model call beyond these asks you first.")
    frame = ([f"  Task call frame: planned {bounds[0]} total, worst case {bounds[1]} within correction limits."]
             if bounds is not None else [])
    return ("Model calls", [f"Approving also says yes to these {count}, on your subscriptions:"
                            if calls else "None are planned.",
                            *("  " + line for line in lines),
                            *frame,
                            "The build checks, Git, reports and cleanup call no model. " + extra])


def render(heading, name, pairs, binding, *, verbose, colour):
    """The summary as text: the heading, the labelled rows and, when asked for, the exact stored identity."""
    tones = {label: (BOLD_YELLOW if label == "You approve" else BOLD) for label, _ in pairs} if colour else None
    lines = [f"{heading} · {name}", *rows(pairs, tints=tones)]
    if verbose:
        lines += ["", "Exact identity stored with the approval:", json.dumps(binding, indent=2)]
    return "\n".join(lines)
