"""Correction rounds and the review evidence retained across them."""
import re

from .build_profiles import has_test_syntax_error
from .call_budget import PENDING_IMPLEMENTATION, REFUSED_BATCH, save_refusal
from .core import require, sha
from .quality import BUILD_SAID_CHARACTERS, BUILD_SAID_LINES, own_test
from .rules import blocking_findings


NO_CORRECTION = "no correction is left"
WRITERS = {"developer": "the developer", "documentation": "the documentation writer"}


def review_evidence(flow):
    """Blocking findings and candidate identities survive eviction of the full reports."""
    history = flow.data.get("correction_history") or []
    if not history:
        return []
    rounds = history[0].get("earlier_reviews", []) + history
    return [entry for entry in rounds if entry.get("findings")]


def progress_tests(flow):
    """The test files and their pre-round digests. The marker lives and resets with correction history."""
    history = flow.data.get("correction_history")
    return history[-1].get("progress_tests") if history else None


def progress_field(flow):
    """Ask only the code reviewer, and only with complete evidence at the review limit."""
    if flow.progress_tests():
        return "regressions_verified"
    limit = flow.review_corrections()
    if not limit or limit != flow.cfg["verrun"]["max_correction_iterations"] or not flow.test_route():
        return None
    if len(flow.review_evidence()) == limit and flow.history_summary()[1]:
        return "previous_findings_resolved"
    return None


def review_corrections(flow):
    """Corrections a final review asked for; 0 when correction_history is gone (new baseline or refinement)."""
    if "correction_history" not in flow.data:
        return 0
    return flow.data.get("review_corrections", 0)


def new_test_syntax(flow, records):
    """A single failed GREEN check, before reports, on a candidate whose baseline built successfully."""
    failed = [item for item in records if not item["passed"] and not item.get("reason")]
    if len(failed) != 1 or flow.task.get("verification") != "green":
        return False
    record = failed[0]
    # A capped summary may omit another diagnostic, including a production error.
    if diagnostics := record.get("syntax_diagnostics"):
        record = {**record, "build_said": diagnostics}
    said = record.get("build_said") or []
    if (record.get("diagnostics_complete") is not True or not said
            or not record.get("syntax_diagnostics") and (
                len(said) >= BUILD_SAID_LINES or len("\n".join(said)) >= BUILD_SAID_CHARACTERS)):
        return False
    if (record.get("exit_code") != 1 or record.get("tests") != 0 or record.get("failure_details")
            or record.get("failures") or record.get("errors") or record.get("environment_failure")
            or not (record.get("baseline") or {}).get("passed")
            or record.get("candidate") != flow.candidate_hash()
            or (flow.data.get("auto_recheck") or {}).get("outcome") == "pending"):
        return False
    new = {path: flow.data["edits"][path] for path in flow.task.get("test_files", ())
           if flow.new_test(path) and path in flow.data["edits"]}
    return bool(new) and has_test_syntax_error(record, new)


def correction(flow, reason, *, tests=False, failing=None, source=None, review=False, failed=None, item=None,
               owner_extra=False,
               test_writer_first, implementation_findings, failure_signature, redact_history):
    updated, flagged = flow.updated_paths(), bool(tests)
    if failed and not failing and not review and new_test_syntax(flow, failed):
        tests = True
    if review and item is not None:
        blocking = blocking_findings(item)
        # A security review asking for changes is never an approval. Keep it separately for the owner,
        # including when the only fix is outside the approved scope.
        flow.data["blocking_review"] = {"candidate": flow.data.get("verified_candidate"),
                                        "security": "security" in str(source), "review": item, "at_limit": False}
        # First of all, also before the budget: nothing is said, counted or called for a finding no writer may fix.
        flow.stop_outside_scope(blocking, "final security review" if "security" in str(source) else "final review")
        tests = test_writer_first(flow.task, blocking, flagged, updated)
    budget = flow.cfg["verrun"]["max_correction_iterations"]
    reviewed = flow.review_corrections()
    # Two pots, each limited by the budget; data["corrections"] stays the total of both.
    used = reviewed if review else flow.data["corrections"] - reviewed
    # The findings of the final review that asks for this correction: their line is said once the route is known.
    found = (item.get("findings") or []) if review and item is not None else None
    extend = bool(review and item and used == budget and flow.can_extend_review(item))
    if extend or (owner_extra and review and item and used == budget):
        budget += 1
    if found is not None and used >= budget:
        flow.data["blocking_review"]["at_limit"] = True
        flow.say_findings(found, NO_CORRECTION)
    require(used < budget and not flow.progress_tests(), "Correction limit reached; inspect the evidence")
    left = (implementation_findings(flow.task, blocking_findings(item), guess=flagged, updated=updated)
            if tests and flow.test_route() and item else [])
    if extend:
        flow.reserve_progress_calls(bool(left), found)
    elif left:
        # Both writers and the final review(s) must fit before the task is moved: nothing starts otherwise.
        batch = 2 + (2 if flow.security_review() else 1)
        flow.keep_round(batch, found)
    elif flow.call_limit is not None:
        # The writer (test writer or implementation writer) and the final review(s) that judge it must all fit.
        # The writer is counted without looking for a saved answer: its prompt is not built yet, as in the
        # mixed round above. A writer beyond the approved calls is checked too, so the stop is the limit and
        # nothing is counted or moved. One case keeps the question of spend(): a failed build whose final
        # review(s) are still among the approved calls, where the owner is asked about the writer alone. That
        # question is put here, before anything is counted or moved, and the status names the whole round.
        calls = 1 + flow.final_reviews()
        extra = []
        if failed is not None and flow.data.get("model_calls") is not None:
            writer = flow.call("tests", "test_writer") if tests else flow.call("correct", flow.implementation_role())
            extra = flow.beyond_approved([writer], False)[1]
        if not extra or any(call["stage"] == "final-review" for call in extra):
            flow.keep_round(calls, found)
        elif flow.calls_made() + calls > flow.call_limit:
            save_refusal(flow, calls, flow.calls_made())
            first = str(source or reason).splitlines()
            # Reserve the extra calls. The writer counts its start when it is actually invoked.
            flow.spend(extra, first[0][:200] if first and first[0] else None, reserve=True)
            flow.keep_round(calls, found)  # a yes to a writer whose round does not fit still starts nothing
    flow.data.pop(REFUSED_BATCH, None)  # a correction that goes on is not refused, whatever asked for it
    note = None
    if failed is not None:
        note = flow.seen_before("green", flow.candidate_hash(), failure_signature(failed),
                                "the corrected candidate is one that was checked before and it fails the same "
                                f"way. {reason}")
    if note:
        flow.data.setdefault("failures_seen", []).append(note)
    if owner_extra:
        flow.note_intervention("person_correction", "Approved one extra correction for the final review", save=False)
    count = used + 1
    flow.data["corrections"] += 1
    flow.data["review_corrections"] = reviewed + (1 if review else 0)
    history = flow.data.setdefault("correction_history", [])
    entry = {"round": flow.data["corrections"], "source": redact_history(str(source or ""))[:200],
             "reason": redact_history(str(reason))[:600]}
    if review and item is not None:
        # Each blocking finding of the final review is kept whole, as its own text, beside the shortened report.
        tail = "\n\nBlocking findings:\n" + "\n".join(f"- {found_item['text']}" for found_item in blocking)
        report = str(reason)
        if report.endswith(tail):
            report = report[:-len(tail)]
        entry["report"] = redact_history(report)[:600]
        entry["findings"] = [redact_history(found_item["text"]) for found_item in blocking]
        if flow.data.get("verified_candidate"):
            entry["candidate"] = flow.data["verified_candidate"]
    if extend:
        before = flow.tests_before_updates()
        entry["progress_tests"] = {path: sha(before[path].encode()) if path in before else None
                                   for finding in blocking for path in finding["edits"]
                                   if path in flow.task["test_files"]}
    history.append(entry)
    if len(history) > 3:
        # Keep the archive on the oldest retained entry. A build recheck pops the newest
        # entry, and a new baseline or refinement clears the whole history.
        old = history.pop(0)
        earlier = old.get("earlier_reviews", [])
        if old.get("findings"):
            earlier.append({"round": old["round"], "findings": old["findings"],
                            "candidate": old.get("candidate")})
        if earlier:
            history[0]["earlier_reviews"] = earlier
    flow.data.pop("test_failures", None)
    flow.data.pop("green_correction", None)
    flow.data.pop(PENDING_IMPLEMENTATION, None)  # a stale step never turns another round into a mixed one
    if tests and flow.test_route():
        if failed:
            flow.tests_back("GREEN found a syntax error in a new test. Repair the syntax.\n\n" + reason,
                            f"Test correction {count}/{budget}: GREEN found a syntax error in a new test",
                            syntax_only=True)
            return
        if left:
            # Saved before the test writer is called: a pause, a stop or a crash continues with the second step.
            text = flow.correction_reason(item, only=left)
            flow.data[PENDING_IMPLEMENTATION] = {"reason": f"{source}\n\n{text}" if source else text}
        if found is not None:
            both = f"the test writer and {WRITERS[flow.implementation_role()]} correct {{them}}"
            flow.say_findings(found, both if left else "the test writer corrects {them}", "tests", "test_writer",
                              mixed=bool(left))
        flow.tests_back("The final review requires test changes.\n\n" + reason,
                        f"Test correction {count}/{budget}: final review requires test changes"
                        + (" (one extra round after verified progress)" if extend else ""))
        return
    # Not on the RED route: those tests have failed before the fix, so a failure after it is the fix's.
    if (flow.test_route() and not flow.red_route() and failing
            and all(own_test(flow.task, test) for test in failing)
            and all(test.get("type", "").rsplit(".", 1)[-1] in {"AssertionError", "AssertionFailedError"}
                    for test in failing)):
        # Every failure is in the task's own tests: the implementation writer may say the test is wrong.
        flow.data["test_failures"] = failing
    elif flow.in_updated_tests(failing):
        flow.data["test_failures"] = failing  # an approved change may be wrong, on either route
    # The first line says where the correction comes from: the writer reads it, and so does the owner
    # when the correction needs a model call beyond the approved number.
    flow.data["correction_reason"] = f"{source}\n\n{reason}" if source else reason
    if found is not None:
        role = flow.implementation_role()
        flow.say_findings(found, f"{WRITERS[role]} corrects {{them}}", "correct", role)
    flow.state.move("IMPLEMENTATION", f"{'Review correction' if review else 'Correction'} {count}/{budget}")


def failure_signature(records):
    """How checks failed, worded the same for the same failure: no times, addresses, paths of one run or counts."""
    def plain(text):
        text = re.sub(r"(?<![\w.])/(?:[^\s/:]+/)+", "", str(text or ""))  # the folders of an absolute path
        return re.sub(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|0x[0-9a-fA-F]+"
                      r"|(?<=@)[0-9a-f]+\b|\btmp\w+|\d+", "#", text)  # Java prints an object as Type@1b6d3586
    return [[record["gate"], record.get("exit_code"),
             sorted([item.get("suite"), item["test"], item.get("type"), plain(item.get("message"))]
                    for item in record.get("failure_details") or [])] for record in records if not record["passed"]]
